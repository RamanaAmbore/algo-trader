"""
NAV calculation — firm-level daily aggregate.

NAV = Σ by_account[account]["nav"]   — EACH account's own, correctly
                                        chosen per-account formula (see
                                        below), summed across every
                                        funded account.

KITE REAL-CASH NAV FIX (2026-12-03 — CURRENT formula for a Kite
account; SUPERSEDES the "COVERED account" bullet of the 2026-11-30
section below, which is kept, unedited, purely as incident history):

  Two confirmed, live, real-money defects in the 2026-11-30 "v5"
  formula for a COVERED (today: Kite) account:

    Defect A — v5 substituted real cash for the Console-synced
    `cumulative_realized_pnl` figure. Those are NOT the same number:
    cash also reflects deposited capital, holdings cost, and premium
    still owed on open shorts, none of which `cumulative_realized_pnl`
    captures. Live-verified exact gap on ZG0790 (2026-12-03): the v5
    formula under-stated NAV by ₹6,49,212; on ZJ6294 by ₹2,91,707.

    Defect B — Kite always reports `realised = 0` on every row. When a
    position closes same-day, its P&L stays entirely in `unrealised`
    (confirmed live: ZJ6294's closed GOLD26DEC125000PE, qty 0,
    `unrealised = +3,23,900`, `realised = 0`). v5 counted `unrealised`
    only for OPEN (`quantity != 0`) rows and `realised` only for
    CLOSED (`quantity == 0`) rows — so that closed row contributed
    NOTHING to NAV, invisible until the next (often-stale) Console
    sync backfilled it.

  CORRECTED formula, Kite accounts ONLY (selected via `broker_kind ==
  "kite"`, resolved per account by `_resolve_broker_kind_for_account()`
  — NEVER by `broker_pnl_history` coverage; see that function's own
  docstring for why coverage is the wrong key once
  `cumulative_realized_pnl` no longer drives `nav` for any account):

      nav(kite_account) = holdings_mtm
                         + kite_positions_mtm   (_positions_kite_mtm_from_df)
                         + kite_cash            (_funds_kite_cash_from_df)

  `kite_cash` = `opening_balance − option_premium` — the SIGN-FLIPPED
  sibling of the pre-fix `cash_total` (`opening_balance +
  option_premium`, which stays unchanged for every account's
  informational `cash` field and the Dhan/Groww formula below).
  Confirmed live 2026-12-03: `util option_premium` equals MINUS
  today's net option premium cash flow exactly — subtracting it
  restores today's real premium receipt/payment into `opening_balance`
  (this morning's cash, before today's premium flow).

  `kite_positions_mtm` classifies each row via the existing
  `parse_tradingsymbol()` parser (never a second regex):
    - option (`kind == 'opt'`): `quantity × last_price` — the row's
      open market value, for ANY quantity, including a same-day-
      closed `quantity == 0` row (which correctly contributes 0 — its
      exit premium is already in `kite_cash` via the sign flip above;
      adding the row's `pnl` on top would double-count it — this is
      the exact point where an earlier draft of this fix, modelled on
      the task's own hand-worked "qty×LTP PLUS pnl" sketch, was wrong
      and had to be corrected after live reconciliation against
      ZJ6294's real numbers).
    - everything else (futures, or any row the parser can't classify):
      `_kite_nonoption_term()` — see that function's own docstring for
      the full UNVERIFIED-but-IMPLEMENTED (2026-12-04) futures-
      settlement assumption: an overnight-carried leg
      (`overnight_quantity != 0`) uses today-only M2M (`m2m`/
      `day_change_val`), a same-session leg uses `pnl`. Does NSE/MCX's
      daily cash settlement of futures MTM separately touch
      `opening_balance` for a carried position's prior-day move? Not
      resolved either way by 2026-12-03's live data — both Kite
      accounts' only two futures rows were opened same-session, where
      `pnl == m2m == day_change_val`, so this choice did not move that
      day's reported numbers. See the dated CLAUDE.md entry for the
      diagnostic that settles it (and the corrected per-outcome
      action table — an earlier version of that diagnostic here was
      itself wrong and has been replaced).

  `cumulative_realized_pnl`/`cash_flows_net` are now PURELY
  INFORMATIONAL for every account (never load-bearing for `nav`) — see
  `_nav_account_row()`'s own docstring. `nav_formula` keeps the SAME
  two string values ("v5" / "v4_fallback") the 2026-11-30 fix
  introduced, so no downstream route/test consumer that branches on
  that string needs to change; only `"v5"`'s MEANING changed.

  `by_account[acct]` also carries `nav_cash`/`nav_positions` (2026-12-04
  addition) — the exact two terms THIS row's `nav` was built from
  (Kite: `kite_cash`/`kite_positions_mtm`; non-Kite:
  `cash`/`positions_mtm_v4`), so `nav == nav_cash + nav_positions +
  holdings_mtm` holds universally. The pre-existing `cash`/`pos_m2m`
  informational fields do NOT sum to `nav` for a Kite row anymore —
  known frontend consumers of that older assumption
  (`PerformancePage.svelte`'s NAV grid,
  `pulseColumns.js:mkNavBreakdownCols()`) have NOT yet been updated to
  read the new fields — see the dated CLAUDE.md entry.

  Before/after reported below is computed on the raw margins/positions
  rows captured by a live prod probe on 2026-12-03, BEFORE this fix
  was written — it is not yet independently re-observed post-deploy:
  ZG0790 ₹1,11,19,348.68 → ₹1,17,68,560.85; ZJ6294 ₹87,01,762.51 →
  ₹89,93,469.50 (unaffected by the 2026-12-04 futures refinement —
  both accounts' futures rows were opened same-session that day).

  Dhan/Groww (`broker_kind != "kite"`) formula is UNCHANGED, byte-
  identical to the 2026-11-30 "UNCOVERED account" bullet below.

PER-ACCOUNT FORMULA CHOICE (2026-11-30, operator-approved — kept as
incident history; the "COVERED account" bullet below is SUPERSEDED by
the section above for which formula a Kite account actually uses — the
"UNCOVERED account" bullet is still exactly correct and still governs
every non-Kite account today):

  • COVERED account (real `broker_pnl_history` coverage exists — today:
    Kite accounts) uses the v5 formula, cash EXCLUDED:

        nav(account) = holding.cur_val
                      + position.unrealised (qty != 0)
                      + cumulative_realized_pnl(account)
                      + cash_flows_net(account)

  • UNCOVERED account (no `broker_pnl_history` coverage at all, a mask
    collision, or the coverage query itself failing this cycle — today:
    every Dhan/Groww account) uses the OLD v4 formula, cash INCLUDED,
    VERBATIM:

        nav(account) = (cash_sod + option_premium)
                      + (position.unrealised (qty != 0) + position.realised)
                      + holding.cur_val

  Why per-account, not firm-wide: an earlier version of this redesign
  applied the v5 formula to EVERY account, firm-wide, unconditionally.
  For an account with no `broker_pnl_history` coverage, that was a
  REGRESSION relative to v4 — see "Why v5 replaces v4" below for the bug
  v5 fixes, then read this paragraph for the bug THAT fix introduced: v4
  did not lose a closed position's realized P&L for such an account,
  because it already hit real broker cash (`cash_total`); v5-firm-wide
  EXCLUDED that cash from `nav` while having no persistent realized-P&L
  record to fall back to for that account — so the exact loss v5 exists
  to stop losing was, for an uncovered account, lost a SECOND, different
  way. The per-account branch above restores the OLD v4 math, in full,
  for exactly the accounts that have no persistent record to rely on
  instead — see `_nav_account_row()` for the implementation and
  `_fetch_realized_pnl_phase()` for how `covered` is resolved per
  account (including the mask-collision and coverage-query-failure
  edge cases, which are flagged `_UNDERSTATED_TAG`; genuinely having
  no coverage at all is NOT flagged — it is a deliberate, equally-valid
  formula choice for that account, not a degraded state).

Why v5 replaces v4's single `positions_mtm` term, for a COVERED account
(2026-11-30, operator-approved):

  v4's `positions_mtm` term summed `unrealised[qty!=0] + realised`
  (ungated) — the `realised` leg is the BROKER'S own DAY-SCOPED
  realized P&L for that position. Once a position closes and rolls off
  the broker's response the next trading day, that row (and its
  `realised` figure) simply stops being returned — it is not carried
  forward anywhere in the v4 formula EXCEPT implicitly, via the fact
  that it already hit real broker cash, which v4's `cash_total`
  (`cash_sod + option_premium`) captures as a byproduct of cash
  actually moving. Confirmed via live prod data: GOLD26NOV125000PE had
  a running loss of −₹3,53,500 in `daily_book` as of 2026-11-22; by
  2026-11-27 the position closed and the symbol disappeared from
  `daily_book` entirely. v4's `cash_total` already carries that loss
  forward (cash is real), so v4 does NOT lose it — but it does so only
  because `cash_total` happens to track cumulative cash movements, not
  because the formula has an explicit, auditable "cumulative realized
  P&L" term. v5 makes that term explicit and persistent, sourced from
  `broker_pnl_history` (Kite Console / Dhan backfill), rather than
  leaning on cash's incidental memory of it.

  v5 formula, by component:

  • `holdings_mtm` — UNCHANGED from v4 (`_holdings_from_df`). Σ cur_val
    (qty × LTP) across all holdings.
  • `unrealised_live` — the OPEN-positions-only leg of v4's old
    `positions_mtm` (`unrealised[qty!=0]`). The `realised` leg that
    used to live here is DELIBERATELY DROPPED — it is replaced by the
    `cumulative_realized_pnl` term below, which never loses it once
    the position rolls off the broker's response.
  • `cumulative_realized_pnl` — the FIRM-WIDE, NEVER-LOST realized P&L
    per account, computed from `backend/api/algo/pnl_history.py`'s
    `get_accumulated_pnl()` (reused, not reinvented — that function's
    own docstring explains why a bare `SUM(realized_pnl)` would
    double-count a re-pulled month). TODAY's own realized trades are
    folded in from the SAME positions fetch's `realised` column
    (`_positions_realised_only_from_df`), since `broker_pnl_history` is
    synced periodically, never intraday-live. See
    `_fetch_realized_pnl_phase()`'s own docstring for the exact
    coverage/freshness/fallback rules. This term is informational for
    EVERY account (always computed, always returned), but it ONLY
    drives `nav` for a COVERED account — see the per-account formula
    choice above. For an account with no `broker_pnl_history` coverage
    at all (today: every Dhan/Groww account — Dhan has no P&L-statement
    API endpoint at all, and Groww is not synced yet), this term still
    falls back to ONLY today's day-scoped `positions.realised` for
    DISPLAY, but that account's `nav` uses the v4 fallback instead — see
    above. This is a deliberate, equally-valid, currently-permanent
    per-account formula choice for Dhan/Groww today, NOT flagged
    `_UNDERSTATED_TAG` for that reason alone.
  • `cash_flows_net` — a forward-looking placeholder for real investor
    capital deposit/withdrawal tracking. See `_resolve_net_cash_flows()`'s
    own docstring — it ALWAYS returns 0.0 today; there is no real
    deposit/withdrawal ledger data to read yet.

  `cash_total` (the OLD v4 cash term, `cash_sod + option_premium`) is
  STILL COMPUTED and STILL RETURNED at the top level, as an
  INFORMATIONAL AGGREGATE — summed across every account regardless of
  which formula actually drove that account's own `nav`. Inside
  `by_account[...]["cash"]` it is ALSO always informational — but for
  an uncovered account it additionally feeds that SAME account's own
  `nav` directly, via the v4-fallback branch above. This was a
  deliberate choice between "keep cash_total purely informational
  firm-wide" and "repurpose the field firm-wide" (both were offered as
  acceptable by the operator-approved spec) — the per-account branch
  above is the resolution: `cash_total`/`cash` stay informational-only
  at the AGGREGATE and COVERED-account level, while silently also being
  the correct `nav` ingredient for an UNCOVERED account specifically.

Operator framework carried over from v3/v4, UNCHANGED for the two
terms that still apply:

  • Collateral has zero impact on NAV. Pledged stock is the SAME
    stock already counted in holdings.cur_val — including
    funds.collateral would double-count it.
  • Only M2M unrealized gains/losses move NAV via the open-positions
    leg. Holdings contribute cur_val (qty × LTP) — you DO own the
    shares, so the full mark-to-market value is your wealth. Pledged
    shares are already counted via funds.net (haircut collateral), so
    non-pledged holdings are what fetch_holdings returns.
  • Option premium cash flow is NAV-neutral; M2M gain/loss on the
    position is what actually moves NAV (operator principle,
    2026-12-01). Selling an option credits cash with the premium
    received, but that premium is not new wealth — it is cash taken
    in exchange for the position's own liability, which is marked to
    market via `unrealised`/`pos_m2m`, not via the cash itself. So the
    premium received must NOT inflate NAV. Symmetrically, buying an
    option debits cash by the premium paid, but that cash was simply
    converted into a position of equal value at that instant, so the
    premium paid must NOT deflate NAV either. `util option_premium`
    (`_funds_from_df` above) is the mechanism that neutralizes this:
    confirmed live to go NEGATIVE on a net-short book and (by the same
    logic) positive on a net-long book, so adding it to
    `avail_opening_balance` cancels the premium cash flow back out
    before `cash` ever reaches a `nav` formula. Only the position's
    own M2M move from here — a real price change, not the premium
    transfer at entry — is what should change NAV.

LTPs come from the same fallback chain the strategy unrealised
calc uses: KiteTicker tick_map (zero broker quota for subscribed
symbols) → row.last_price. Symbols with no LTP available contribute
0 to the MTM (under-estimate is safer than refusing to compute).

Caller responsibility:
- Pass an active asyncio session (not running on the chase loop
  thread).
- The daily background task (`_run_nav_compute_once`, background.py)
  calls this once per day at the MCX close-settled moment (≈23:45 IST,
  2026-09 fix — previously an inaccurate fixed 16:00 IST that predated
  MCX's own 23:30 close); the operator can also trigger via the admin
  endpoint for ad-hoc recompute / backfill.

SSOT (2026-09 NAV consolidation, carried forward into v5 and its
2026-11-30 per-account correction): this module is the ONLY place the
formula is computed, firm-level AND per-account
(`compute_firm_nav()["by_account"]`). The frontend no longer
maintains a parallel implementation — `GET /api/nav/by-account`
(backend/api/routes/nav.py) returns this module's own `by_account`
breakdown directly. Any future formula revision only needs to change
this file. `by_account`'s `cash`/`pos_m2m`/`holdings_mtm`/`nav` keys are
UNCHANGED in shape from v4 (every existing consumer — the route, the
frontend's `frontend/src/lib/data/nav.js`, `auth.py`'s public
firm-nav route, `investor.py`, `background.py`'s NAV log lines — keeps
working with no caller-side change needed); `pos_m2m`'s MEANING
changed (now `unrealised_live` only, ALWAYS — regardless of which
formula drives that account's `nav`) and `cash`'s role is now DUAL:
purely informational for a covered account, but also the correct `nav`
ingredient for an uncovered account (see the per-account formula choice
above). Three NEW keys — `cumulative_realized_pnl`, `cash_flows_net`
(informational, firm-level and per-account) and `nav_formula`
(per-account only, `"v5"` or `"v4_fallback"`) — are additive: present
in `by_account` (and the first two also at the top level) for any
future consumer, but not read by any pre-v5 route/struct.

AMENDMENT (2026-12-04): "keeps working with no caller-side change
needed" above is true only in the narrow sense of key/shape
compatibility (no KeyError). It is NOT true in the sense of "still
displays a correct NAV breakdown" — at least two frontend consumers
(`PerformancePage.svelte`'s NAV grid, `pulseColumns.js:
mkNavBreakdownCols()`) render `cash + pos_m2m + holdings_mtm` as a
visual explanation of `nav` for a Kite row, and that no longer sums
correctly post-2026-12-03 (the row's real breakdown is `nav_cash +
nav_positions + holdings_mtm` — see `_nav_account_row()`'s own
docstring). This was NOT fixed as part of the Kite real-cash NAV fix
(frontend is out of that fix's domain) — see the dated CLAUDE.md entry
for the required frontend-agent follow-up.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Optional

import polars as pl

logger = logging.getLogger(__name__)


def _funds_from_df(df) -> tuple[float, list[str]]:
    """Vectorized extraction of (cash_total, accounts) from a margins DataFrame.

    NAV cash term (v4): SOD cash (avail opening_balance) + `util
    option_premium`. Despite its name, that field is NOT long-only —
    confirmed live 2026-11-30 it goes NEGATIVE on a net-short-options
    book (e.g. -15.1L / -12.5L on two accounts holding mostly short
    NFO/MCX options), so it behaves as a NET premium figure (long
    debits positive, short credits negative), not a pure "cash spent
    on long options" debit as this docstring previously described.
    Mirrors the corrected comment on `routes/funds.py`'s `_COL_MAP`
    (same empirical finding, one data point, not confirmed against
    Zerodha's own field-level docs). See module docstring for why the
    term is used at all.

    Returns (cash_sum, list_of_account_strings).
    """
    if df is None or df.empty:
        return 0.0, []

    lf = pl.from_pandas(df, nan_to_null=True)

    # Resolve cash column — prefer "avail opening_balance", fall back to "cash".
    if "avail opening_balance" in lf.columns:
        cash_col = pl.col("avail opening_balance").cast(pl.Float64, strict=False).fill_null(0.0)
    elif "cash" in lf.columns:
        cash_col = pl.col("cash").cast(pl.Float64, strict=False).fill_null(0.0)
    else:
        cash_col = pl.lit(0.0)

    # Resolve premium column — prefer "util option_premium", fall back to "option_premium".
    if "util option_premium" in lf.columns:
        prem_col = pl.col("util option_premium").cast(pl.Float64, strict=False).fill_null(0.0)
    elif "option_premium" in lf.columns:
        prem_col = pl.col("option_premium").cast(pl.Float64, strict=False).fill_null(0.0)
    else:
        prem_col = pl.lit(0.0)

    cash_sum = float(
        lf.select((cash_col + prem_col).sum()).to_series()[0] or 0.0
    )

    accounts: list[str] = []
    if "account" in lf.columns:
        accounts = (
            lf.filter(
                pl.col("account").is_not_null()
                & (pl.col("account").cast(str) != "TOTAL")
                & (pl.col("account").cast(str) != "")
            )
            .select(pl.col("account").cast(str).unique())
            .to_series()
            .to_list()
        )

    return cash_sum, accounts


def _resolve_broker_kind_for_account(acct: str) -> str:
    """Normalise `backend.brokers.registry._broker_id_for(acct)` (the
    codebase's one canonical, DB-backed broker-identity resolver — see
    that function's own docstring for its resolution order) into the
    same three-bucket vocabulary `broker_apis._broker_kind()` already
    uses: `"kite"` / `"dhan"` / `"groww"`.

    2026-12-03 Kite real-cash NAV fix (see nav.py module docstring):
    the per-account formula choice below is now keyed on broker
    IDENTITY, not on whether `broker_pnl_history` happens to have a
    synced row for that account (`covered`, as the pre-fix version of
    this module did). Keying on coverage would have silently applied
    the Kite-specific formula (sign-flipped premium, `qty × LTP` for
    options) to any OTHER broker that later gains a Console-style P&L
    sync — those brokers' raw margins/positions field semantics are not
    guaranteed to match Kite's, so that formula must stay Kite-only by
    construction, never by an incidental data-coverage fact.

    Best-effort — any resolution failure (cold registry, DB
    unreachable) defaults to `"kite"`, matching `_broker_id_for()`'s own
    documented step-3 default ("every account today is Kite"); this
    mirrors `broker_apis._broker_kind(broker)`'s identical default for
    a `None` broker.
    """
    try:
        from backend.brokers.registry import _broker_id_for
        bid = (_broker_id_for(acct) or "").lower()
    except Exception:
        return "kite"
    if "dhan" in bid:
        return "dhan"
    if "groww" in bid:
        return "groww"
    return "kite"


def _funds_kite_cash_from_df(df) -> tuple[float, list[str]]:
    """Kite-only per-account cash term for the NAV formula (2026-12-03
    fix — see nav.py module docstring's "Kite real-cash NAV fix"
    section): `opening_balance − option_premium`, the SIGN-FLIPPED
    sibling of `_funds_from_df()`'s informational `cash_total`
    (`opening_balance + option_premium`).

    Confirmed live 2026-12-03 against ZG0790/ZJ6294's real margins:
    `util option_premium` equals MINUS today's net option premium cash
    flow exactly (e.g. ZG0790 sold ₹7,86,950 of premium today —
    `avail opening_balance - avail cash` showed none of it yet, SOD
    cash was unchanged — while `util option_premium` read exactly
    −7,86,950). So `opening_balance` is this morning's cash BEFORE
    today's premium flow, and SUBTRACTING `option_premium` (a double
    negative on a short book) restores today's real premium receipt
    into the figure. `_funds_from_df()`'s `+option_premium` convention
    is UNCHANGED and must stay that way — it feeds the Dhan/Groww
    `v4_fallback` nav path (byte-identical, untouched by this fix) and
    the informational `cash`/`cash_total` display fields for every
    account, Kite included.

    Returns (cash_sum, accounts) — same shape as `_funds_from_df()`, so
    it can be used by `_accumulate_by_account()` identically.
    """
    if df is None or df.empty:
        return 0.0, []

    lf = pl.from_pandas(df, nan_to_null=True)

    if "avail opening_balance" in lf.columns:
        cash_col = pl.col("avail opening_balance").cast(pl.Float64, strict=False).fill_null(0.0)
    elif "cash" in lf.columns:
        cash_col = pl.col("cash").cast(pl.Float64, strict=False).fill_null(0.0)
    else:
        cash_col = pl.lit(0.0)

    if "util option_premium" in lf.columns:
        prem_col = pl.col("util option_premium").cast(pl.Float64, strict=False).fill_null(0.0)
    elif "option_premium" in lf.columns:
        prem_col = pl.col("option_premium").cast(pl.Float64, strict=False).fill_null(0.0)
    else:
        prem_col = pl.lit(0.0)

    cash_sum = float(
        lf.select((cash_col - prem_col).sum()).to_series()[0] or 0.0
    )

    accounts: list[str] = []
    if "account" in lf.columns:
        accounts = (
            lf.filter(
                pl.col("account").is_not_null()
                & (pl.col("account").cast(str) != "TOTAL")
                & (pl.col("account").cast(str) != "")
            )
            .select(pl.col("account").cast(str).unique())
            .to_series()
            .to_list()
        )

    return cash_sum, accounts


def _funds_null_cash_accounts(df) -> list[str]:
    """Return accounts in `df` whose cash figure (avail opening_balance /
    cash) is genuinely null — sibling to `_funds_from_df`, which
    `fill_null(0.0)`s this same column for arithmetic. Callers append an
    `_UNDERSTATED_TAG`-prefixed entry per account this returns, so a
    broker-confirmed missing cash figure defers the NAV write instead of
    silently landing as a confirmed ₹0 (2026-10 audit fix).

    Deliberately scoped to the CASH component only — NOT the premium
    column (`util option_premium` / `option_premium`). Groww's margins
    endpoint has no confirmed source field for option premium at all
    (see `groww.py:_groww_margin_utilised`'s docstring — "no confirmed
    Groww source field on this endpoint at all"), so a null premium
    there is a permanent, by-design limitation of that broker, not a
    per-cycle fetch gap. Tagging every Groww-account null premium as
    UNDERSTATED would mark every NAV snapshot for any firm with an
    active Groww account understated forever, defeating the entire
    purpose of the skip/force-write policy (see `_UNDERSTATED_TAG`'s own
    docstring) rather than catching a genuine gap. Dhan's `sodLimit`
    (mapped to `avail opening_balance`/cash) IS expected to be present
    on a healthy response, so a null there is the kind of "broker didn't
    tell us this cycle" gap this check exists to catch.
    """
    if df is None or df.empty or "account" not in df.columns:
        return []
    lf = pl.from_pandas(df, nan_to_null=True)
    if "avail opening_balance" in lf.columns:
        cash_col = pl.col("avail opening_balance")
    elif "cash" in lf.columns:
        cash_col = pl.col("cash")
    else:
        # No cash-ish column present at all — _funds_from_df already
        # treats this as a flat lit(0.0) for the whole frame, which is
        # a shape mismatch (not a per-account gap); not reported here.
        return []
    return (
        lf.filter(
            cash_col.is_null()
            & pl.col("account").is_not_null()
            & (pl.col("account").cast(str) != "TOTAL")
        )
        .select(pl.col("account").cast(str))
        .to_series()
        .to_list()
    )


def _positions_legs_from_df(df) -> tuple[float, float, list[str]]:
    """Vectorized extraction of (unrealised_sum, realised_sum, accounts)
    from a positions DataFrame — the shared core both `_positions_from_df`
    (v4, kept for backward compat / tests — see its own docstring) and the
    v5 split functions `_positions_unrealised_only_from_df` /
    `_positions_realised_only_from_df` build on, so the two legs are
    computed in exactly ONE vectorized pass regardless of which caller
    wants which slice.

      - unrealised: only for rows where quantity != 0 (broker-computed M2M —
        avoids the F&O notional-vs-value bug; legitimately 0 on flat rows).
      - realised: summed UNGATED (no qty filter). A same-day full exit has
        quantity == 0 but its realised P&L is exactly the value that used
        to go missing from v4's NAV if this leg were dropped entirely —
        gating it on qty != 0 would silently drop it. v5 moves this leg
        OUT of the NAV positions term and into `cumulative_realized_pnl`
        (see nav.py's module docstring) — this function itself is
        unchanged; only which caller does what with the realised leg
        differs.
    """
    if df is None or df.empty:
        return 0.0, 0.0, []

    lf = pl.from_pandas(df, nan_to_null=True)

    qty_col = (
        pl.col("quantity").cast(pl.Float64, strict=False).fill_null(0.0)
        if "quantity" in lf.columns
        else pl.lit(0.0)
    )
    unr_col = (
        pl.col("unrealised").cast(pl.Float64, strict=False).fill_null(0.0)
        if "unrealised" in lf.columns
        else pl.lit(0.0)
    )
    real_col = (
        pl.col("realised").cast(pl.Float64, strict=False).fill_null(0.0)
        if "realised" in lf.columns
        else pl.lit(0.0)
    )

    # Unrealised only where qty != 0 (matches original per-row guard);
    # realised summed ungated — see docstring.
    sums = lf.select(
        pl.when(qty_col != 0.0).then(unr_col).otherwise(pl.lit(0.0)).sum().alias("unr"),
        real_col.sum().alias("real"),
    )
    unr_total = float(sums["unr"][0] or 0.0)
    real_total = float(sums["real"][0] or 0.0)

    accounts: list[str] = []
    if "account" in lf.columns:
        accounts = (
            lf.filter(
                pl.col("account").is_not_null()
                & (pl.col("account").cast(str) != "")
            )
            .select(pl.col("account").cast(str).unique())
            .to_series()
            .to_list()
        )

    return unr_total, real_total, accounts


def _positions_from_df(df) -> tuple[float, list[str]]:
    """Vectorized extraction of (positions_mtm, accounts) from a positions
    DataFrame — the v4 combined leg (`unrealised[qty!=0] + realised`
    ungated). KEPT, UNCHANGED IN BEHAVIOUR, for backward compatibility and
    its existing test coverage (`test_nav_formula.py`, `test_nav_by_account.py`)
    — v5's `compute_firm_nav()` no longer calls this directly; it calls the
    two split functions below instead (`_positions_unrealised_only_from_df`
    feeds the NAV `unrealised_live` term, `_positions_realised_only_from_df`
    feeds the day-scoped-realised leg of `cumulative_realized_pnl`'s
    fallback — see nav.py's module docstring and
    `_fetch_realized_pnl_phase()`). Delegates to the shared
    `_positions_legs_from_df()` so there is exactly one vectorized
    computation of both legs, never two independently-maintained copies.
    """
    unr, real, accounts = _positions_legs_from_df(df)
    return unr + real, accounts


def _positions_unrealised_only_from_df(df) -> tuple[float, list[str]]:
    """v5: the OPEN-positions-only leg of the old combined `_positions_from_df`
    — `unrealised[qty!=0]`, with the `realised` leg DROPPED (it is replaced
    by `cumulative_realized_pnl`, fed in part by
    `_positions_realised_only_from_df` below). Same signature shape as
    `_positions_from_df` so `_accumulate_by_account()` can reuse it
    identically."""
    unr, _real, accounts = _positions_legs_from_df(df)
    return unr, accounts


def _positions_realised_only_from_df(df) -> tuple[float, list[str]]:
    """v5: the SAME-DAY-FULL-EXIT realised leg only — `realised` summed
    ONLY for rows where `quantity == 0`. Feeds
    `_fetch_realized_pnl_phase()`'s fallback/freshness-gap addition, never
    the NAV `unrealised_live` term.

    DELIBERATELY NOT the ungated `realised` leg `_positions_legs_from_df`
    computes for `_positions_from_df` (v4's own contract, unchanged) —
    `positions.realised` is NOT a "today only" delta; per the broker's
    own semantics (confirmed via `_positions_from_df`'s own pre-existing
    docstring, which calls `realised + unrealised` the position's
    lifetime `current_total_profit`), `realised` accumulates across every
    session a still-OPEN position (quantity != 0) has had a partial exit,
    reset only once that position fully flattens. A still-open position
    with a nonzero `realised` (a prior partial exit) would therefore
    re-report the SAME already-synced amount on EVERY subsequent day it
    stays open — and `_fetch_realized_pnl_phase()` would ADD that on top
    of `broker_pnl_history`'s historical sum every single day, double-
    counting it for as long as the position remains open past the
    account's last sync.

    Gating to `quantity == 0` bounds this to the one moment this value is
    least likely to already be double-counted: the exact day a position
    goes fully flat (the GOLD26NOV125000PE-style "same-day full exit"
    case `_positions_from_df`'s docstring already names). This does NOT
    fully eliminate the risk — a position with an EARLIER partial exit
    (already synced in a prior month) followed by a LATER final exit on
    a different day would still have its earlier portion re-added here —
    but it bounds the common case (a still-open position's running
    realised re-counted every single day it stays open) to a narrower,
    far rarer residual (a multi-partial-exit position whose final close
    happens to land after its own earlier exit was already synced).
    Flagged explicitly; not fully solvable without per-trade-date
    tracking, which is out of scope for this redesign.

    Same signature shape as `_positions_from_df` so `_accumulate_by_account()`
    can reuse it identically."""
    if df is None or df.empty:
        return 0.0, []

    lf = pl.from_pandas(df, nan_to_null=True)
    qty_col = (
        pl.col("quantity").cast(pl.Float64, strict=False).fill_null(0.0)
        if "quantity" in lf.columns
        else pl.lit(0.0)
    )
    real_col = (
        pl.col("realised").cast(pl.Float64, strict=False).fill_null(0.0)
        if "realised" in lf.columns
        else pl.lit(0.0)
    )
    real_total = float(
        lf.select(
            pl.when(qty_col == 0.0).then(real_col).otherwise(pl.lit(0.0)).sum()
        ).to_series()[0] or 0.0
    )

    accounts: list[str] = []
    if "account" in lf.columns:
        accounts = (
            lf.filter(
                pl.col("account").is_not_null()
                & (pl.col("account").cast(str) != "")
            )
            .select(pl.col("account").cast(str).unique())
            .to_series()
            .to_list()
        )

    return real_total, accounts


def _kite_nonoption_term(row: dict) -> float:
    """One row's contribution to the Kite positions M2M leg
    (`_positions_kite_mtm_from_df()`) for a NON-option row — a future,
    or any row `parse_tradingsymbol()` cannot classify. Isolated into
    its own function (2026-12-03 fix) so this choice can be swapped in
    ONE place without touching that function's classification logic.

    WORKING ASSUMPTION (2026-12-03, flagged UNVERIFIED — see nav.py
    module docstring's "Kite real-cash NAV fix" section and the dated
    CLAUDE.md entry for the diagnostic that settles it): NSE/MCX's
    daily cash settlement of futures MTM DOES separately credit/debit
    `avail opening_balance` for a carried position's PRIOR-day move —
    i.e. only TODAY's move is still "unsettled" and safe to add on top
    of SOD cash; a prior day's move is already in SOD and must not be
    re-added. Under this assumption:

      - `overnight_quantity == 0` (opened this session, no carry risk):
        `pnl` (since-entry) — identical to today-only M2M since there
        is no "entry before today" to double-count.
      - `overnight_quantity != 0` (carried from a prior session):
        TODAY-ONLY M2M — the row's native `m2m` field when present
        (the live-fetch path's raw, unmodified Kite column — see
        `_enrich_positions()`'s own docstring for why the original
        `m2m` column survives untouched post-enrichment), else
        `day_change_val` (the enriched/snapshot-persisted equivalent —
        see `_fetch_positions_from_snapshot()`'s own docstring for why
        this is the best available substitute when `m2m` itself isn't
        carried into `daily_book`), else falls through to `pnl` as a
        last resort when NEITHER today-only field is available (a
        synthetic/test frame missing all three — never silently 0).

    On 2026-12-03's live data this choice was UNTESTABLE either way:
    ZG0790's and ZJ6294's only two futures rows both had
    `overnight_quantity == 0` (opened same session), where `pnl == m2m
    == day_change_val` exactly — so this fix's reported before/after is
    unaffected regardless of which branch fires. If the diagnostic
    check in CLAUDE.md's dated entry shows `opening_balance` does NOT
    actually absorb a carried future's prior-day move, REVERT this
    function to always use `pnl` (the pre-2026-12-04 shape), since in
    that world today-only M2M would instead UNDER-count an unsettled
    carried position.

    Final fallback (no `pnl` key either — a synthetic/test frame):
    `unrealised + realised`, matching `_positions_legs_from_df()`'s own
    ungated `realised` leg — never a second, independently-derived
    formula.
    """
    try:
        overnight_qty = float(row.get("overnight_quantity") or 0.0)
    except (TypeError, ValueError):
        overnight_qty = 0.0

    if overnight_qty != 0.0:
        m2m = row.get("m2m")
        if m2m is not None:
            try:
                return float(m2m)
            except (TypeError, ValueError):
                pass
        dcv = row.get("day_change_val")
        if dcv is not None:
            try:
                return float(dcv)
            except (TypeError, ValueError):
                pass
        # Neither today-only field available — fall through to pnl below.

    pnl = row.get("pnl")
    if pnl is not None:
        try:
            return float(pnl)
        except (TypeError, ValueError):
            pass
    unr = row.get("unrealised")
    real = row.get("realised")
    try:
        return float(unr or 0.0) + float(real or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _positions_kite_mtm_from_df(df) -> tuple[float, list[str]]:
    """Kite-only per-account positions M2M leg for the NAV formula
    (2026-12-03 fix — see nav.py module docstring's "Kite real-cash NAV
    fix" section). Classifies each row via `parse_tradingsymbol()` (the
    existing, canonical F&O symbol parser — never a second,
    independently-maintained regex):

      - option (`kind == 'opt'`): `quantity × last_price` — the row's
        open market value, for ANY quantity, including a same-day-
        closed `quantity == 0` row (which correctly contributes 0 —
        its exit premium is already reflected in
        `_funds_kite_cash_from_df()`'s sign-flipped cash term; adding
        the row's `pnl` on top here would double-count it — confirmed
        live 2026-12-03: ZJ6294's closed GOLD26DEC125000PE reproduces
        the investigator's "True" NAV only when its `pnl` of +3,23,900
        is NOT separately added).
      - everything else (futures, or any row `parse_tradingsymbol`
        cannot classify as an option): `_kite_nonoption_term(row)` —
        see that function's own docstring for the isolated, flagged
        UNVERIFIED futures-settlement assumption.

    Returns (total, accounts) — same shape as `_positions_from_df()`,
    so `_accumulate_by_account()` can call it identically.
    """
    if df is None or df.empty:
        return 0.0, []

    from backend.api.algo.derivatives import parse_tradingsymbol

    total = 0.0
    for r in df.to_dict(orient="records"):
        sym = str(r.get("tradingsymbol") or "")
        parsed = None
        if sym:
            try:
                parsed = parse_tradingsymbol(sym)
            except Exception:
                parsed = None
        if parsed and parsed.get("kind") == "opt":
            qty = float(r.get("quantity") or 0.0)
            ltp = float(r.get("last_price") or 0.0)
            total += qty * ltp
        else:
            total += _kite_nonoption_term(r)

    accounts: list[str] = []
    if "account" in df.columns:
        accounts = sorted({
            str(a) for a in df["account"].dropna().unique()
            if str(a) and str(a) != "TOTAL"
        })
    return total, accounts


def _resolve_qty_col(lf):
    """Return the Polars expression for the quantity column in a holdings frame."""
    for c in ("quantity", "opening_qty", "opening_quantity"):
        if c in lf.columns:
            return pl.col(c).cast(pl.Float64, strict=False).fill_null(0.0)
    return pl.lit(0.0)


def _row_ltp(sym: str, lf, ticker) -> float:
    """Resolve LTP for a single symbol: ticker first, last_price column fallback."""
    lp = ticker.get_ltp_by_sym(sym) or 0.0
    if lp <= 0 and "last_price" in lf.columns:
        last_prices = lf.filter(
            pl.col("tradingsymbol") == sym
        ).select(
            pl.col("last_price").cast(pl.Float64, strict=False).fill_null(0.0)
        ).to_series()
        lp = float(last_prices[0]) if not last_prices.is_empty() else 0.0
    return lp


def _ltp_or_cv_fallback_sum(lf_no_ltp, ticker) -> float:
    """Sum qty × ticker_ltp when available, else sum cur_val.

    Used for holdings rows where last_price column is absent entirely.
    Ticker is tried first (market value); cur_val is the fallback when ticker
    has no entry (safer than returning 0 for genuine data we trust).
    """
    if lf_no_ltp.is_empty() or "tradingsymbol" not in lf_no_ltp.columns:
        return 0.0
    total = 0.0
    has_cv = "_cv" in lf_no_ltp.columns
    for row in lf_no_ltp.select(
        [c for c in ["tradingsymbol", "_qty", "_cv"] if c in lf_no_ltp.columns]
    ).to_dicts():
        sym = str(row.get("tradingsymbol") or "")
        qty = float(row.get("_qty") or 0.0)
        cv  = float(row.get("_cv") or 0.0) if has_cv else 0.0
        if not sym:
            continue
        lp = ticker.get_ltp_by_sym(sym) or 0.0
        total += (qty * lp) if lp > 0 else cv
    return total


def _ltp_fallback_sum(lf_need_ltp, ticker) -> float:
    """Sum qty × LTP for holdings rows that lack cur_val.

    Looks up each symbol in the ticker first; falls back to the
    last_price column when the ticker has no entry. Symbols with no
    usable price contribute 0 (under-estimate is safer than refusing).
    """
    if lf_need_ltp.is_empty() or "tradingsymbol" not in lf_need_ltp.columns:
        return 0.0
    total = 0.0
    for row in lf_need_ltp.select(["tradingsymbol", "_qty"]).to_dicts():
        sym = str(row.get("tradingsymbol") or "")
        qty = float(row.get("_qty") or 0.0)
        if not sym or qty == 0.0:
            continue
        lp = _row_ltp(sym, lf_need_ltp, ticker)
        if lp > 0:
            total += qty * lp
    return total


def _holdings_from_df(df, ticker) -> tuple[float, list[str]]:
    """Vectorized extraction of (holdings_mtm, accounts) from a holdings DataFrame.

    Uses cur_val when populated. Falls back to qty × LTP for rows where
    cur_val == 0 but qty > 0 (same logic as the original iterrows path).
    """
    if df is None or df.empty:
        return 0.0, []

    lf = pl.from_pandas(df, nan_to_null=True)

    qty_col = _resolve_qty_col(lf)
    cv_col = (
        pl.col("cur_val").cast(pl.Float64, strict=False).fill_null(0.0)
        if "cur_val" in lf.columns
        else pl.lit(0.0)
    )

    # Build _ltp and _has_ltp columns.
    # _has_ltp=False when the column is entirely absent (e.g. synthetic test frames,
    # holdings summaries) — in that case cur_val is trusted directly.
    # _has_ltp=True + _ltp<=0 means broker delivered an explicit zero/null LTP
    # (Dhan/Groww cold-cache), so cur_val is cost basis and needs ticker rescue.
    if "last_price" in lf.columns:
        ltp_col     = pl.col("last_price").cast(pl.Float64, strict=False).fill_null(0.0)
        has_ltp_col = pl.lit(True)
    else:
        ltp_col     = pl.lit(0.0)
        has_ltp_col = pl.lit(False)

    # Rows where both qty and cur_val are zero — skip (same as original).
    # For rows with cv == 0 but qty != 0 we fall back to LTP below.
    lf = lf.with_columns(
        qty_col.alias("_qty"),
        cv_col.alias("_cv"),
        ltp_col.alias("_ltp"),
        has_ltp_col.alias("_has_ltp"),
    ).filter(~((pl.col("_qty") == 0.0) & (pl.col("_cv") == 0.0)))

    if lf.is_empty():
        return 0.0, []

    # Four-way split:
    #   lf_good_cv   — cv != 0 AND last_price column present AND ltp > 0
    #                  → cur_val is a real market value; trust it
    #   lf_stale_ltp — cv != 0 AND last_price column present AND ltp <= 0
    #                  → cur_val is cost basis (Dhan/Groww cold cache);
    #                    route via ticker rescue; contribute 0 if no ticker
    #   lf_no_ltp_col — cv != 0 AND last_price column absent
    #                  → try ticker first (market value), else fall back to cv
    #   lf_zero_cv   — cv == 0 → existing ticker fallback path (unchanged)
    lf_good_cv = lf.filter(
        (pl.col("_cv") != 0.0) & pl.col("_has_ltp") & (pl.col("_ltp") > 0.0)
    )
    lf_stale_ltp = lf.filter(
        (pl.col("_cv") != 0.0) & pl.col("_has_ltp") & (pl.col("_ltp") <= 0.0)
    )
    lf_no_ltp_col = lf.filter(
        (pl.col("_cv") != 0.0) & ~pl.col("_has_ltp")
    )
    lf_zero_cv = lf.filter(pl.col("_cv") == 0.0)

    cv_sum = float(
        lf_good_cv.select(pl.col("_cv").sum()).to_series()[0] or 0.0
        if not lf_good_cv.is_empty() else 0.0
    )
    # stale-LTP and zero-cv need ticker rescue (contribute 0 if no ticker).
    lf_need_rescue = (
        pl.concat([lf_stale_ltp, lf_zero_cv])
        if not lf_stale_ltp.is_empty() and not lf_zero_cv.is_empty()
        else lf_stale_ltp if not lf_stale_ltp.is_empty()
        else lf_zero_cv
    )
    ltp_sum = _ltp_fallback_sum(lf_need_rescue, ticker)

    # No-ltp-col rows: ticker-first, then cv as fallback (not 0).
    no_ltp_col_sum = _ltp_or_cv_fallback_sum(lf_no_ltp_col, ticker)

    mtm = cv_sum + ltp_sum + no_ltp_col_sum

    accounts: list[str] = []
    if "account" in lf.columns:
        accounts = (
            lf.filter(
                pl.col("account").is_not_null()
                & (pl.col("account").cast(str) != "")
            )
            .select(pl.col("account").cast(str).unique())
            .to_series()
            .to_list()
        )

    return mtm, accounts


# Prefix marking an `errors` entry as UNDERSTATED — the leg genuinely
# contributed less than its real value this cycle (no LKG anywhere to
# freeze to), as opposed to an entry that's merely informational (e.g. an
# LKG-substituted account, whose contributed number IS correct, just
# slightly old). `compute_firm_nav()` filters on this prefix to build
# `snap["understated"]`, which is what `write_nav_snapshot()` gates its
# never-poison-a-clean-row check on — an informational-only degradation
# must never block a write (the number is trustworthy), while an
# understated leg always must (2026-09-27 council audit follow-up: an
# earlier version of this fix conflated both severities into the single
# `errors` list, which would have also blocked the write for the common
# "LKG worked fine" case).
_UNDERSTATED_TAG = "UNDERSTATED: "


def _substitute_degraded_frames(dfs: list, kind: str, errors: list[str]) -> list:
    """Detect per-account frames carrying a masked-failure shape
    (`attrs['fetch_failed']` — set by `broker_apis._fetch_*_local` on any
    per-account exception) and substitute the broker layer's own
    last-known-good frame in place of silently letting that account's NAV
    leg contribute a hard zero.

    This closes the exact gap CLAUDE.md's "Staleness indicator freeze
    rule" documents for `positions.py`/`holdings.py`
    (`_is_positions_outage` / `_accounts_flagged_stale`): those routes
    detect the SAME `attrs['fetch_failed']` shape on the SAME per-account
    DataFrame contract `broker_apis.fetch_positions()` /
    `fetch_holdings()` / `fetch_margins()` produce — `nav.py` previously
    checked neither the attrs NOR the resulting `errors` list, so a
    transient single-account broker exception (which returns an EMPTY
    frame with `fetch_failed=True`, not a raised exception — the outer
    per-phase try/except never sees it) silently zeroed that account's
    cash/position/holdings leg with no operator-visible signal.

    Reuses `broker_apis._stale_substitute_frame` — the SAME helper the
    circuit-breaker-open / Dhan-interval-skip paths already call to
    freeze to LKG — rather than inventing a second cache. Two outcomes:

      • LKG exists → the substituted frame carries the account's real
        (if slightly stale) last-known values; it is used exactly like a
        normal successful fetch, and an informational entry is still
        appended to `errors` so `write_nav_snapshot()`'s `note` records
        the degradation even though the number itself is trustworthy.
      • No LKG anywhere (fresh restart / >24h offline) → the substitute
        is itself an empty `fetch_failed=True` frame; there is genuinely
        no last-known-good value to freeze to, so (matching
        positions.py's equivalent "account silently drops out of the
        sum, but is flagged" behaviour) the account contributes 0 and an
        `_UNDERSTATED_TAG`-prefixed entry is appended to `errors` —
        `compute_firm_nav()` filters this prefix into `snap["understated"]`,
        which is what actually gates `write_nav_snapshot()`'s decision to
        skip the write (see `_UNDERSTATED_TAG`'s own docstring).

    VERIFIED reachability (2026-09-27 council audit, empirically confirmed
    — not just inferred): `margins` frames are never routed through
    `broker_apis._apply_backfill_to_list`'s concat (holdings/positions
    are), so every per-account frame's attrs survive intact through
    `fetch_margins()` for BOTH full- and partial-outage shapes — this
    function's detection is fully reliable for margins.

    `positions`/`holdings` reliably preserve attrs ONLY for the
    ALL-accounts-failed shape (the same shape `_is_positions_outage`
    depends on — `_apply_backfill_to_list` returns the original
    per-account list untouched when every frame is empty). In a MIXED
    success/one-account-failure result, `_apply_backfill_to_list` filters
    the failed account's EMPTY frame out of `non_empty` before concat —
    empirically confirmed: the failed account leaves ZERO trace (no row,
    no attrs) in the combined single-element list this function receives,
    so this detection never fires for that shape and the leg silently
    contributes 0 with no error recorded, exactly the original bug
    pattern. Two sub-cases:
      • `positions` has its own R1 in-process substitution
        (`_fetch_positions_local`'s except/None branches already call
        `_stale_substitute_frame` BEFORE returning) — when an LKG
        exists, the substituted frame is non-empty and survives the
        `non_empty` filter with correct values already inline, so this
        gap does NOT apply there. It only applies when NO LKG exists
        anywhere (the substitute itself comes back empty).
      • `holdings` has no equivalent in-process substitution at all
        (`_fetch_holdings_local`'s except/None branches just set
        `fetch_failed=True` on an empty frame, unlike positions) — EVERY
        single-account holdings failure is unreachable by this function,
        LKG-available or not.
    This is a `backend/brokers/broker_apis.py` (`_apply_backfill_to_list`)
    reachability gap, not a `nav.py` one — flagged for the broker-layer
    owner rather than patched here (out of this module's domain). Suggested
    fix: `_apply_backfill_to_list` should stash failed account codes in
    `combined.attrs` (e.g. `attrs['partial_outage']`, mirroring
    `positions.py:_positions_partial_outage_accounts`'s existing
    convention) before returning, so callers above it can still see what
    was silently dropped.
    """
    from backend.brokers.broker_apis import _stale_substitute_frame

    out: list = []
    for df in (dfs or []):
        attrs = getattr(df, "attrs", {}) or {}
        if not attrs.get("fetch_failed"):
            out.append(df)
            continue
        acct = attrs.get("account")
        if not acct and not df.empty and "account" in df.columns:
            acct = df["account"].iloc[0]
        acct = str(acct) if acct else None
        if not acct:
            errors.append(f"{_UNDERSTATED_TAG}{kind}: fetch failed for an unidentified account")
            out.append(df)
            continue
        sub = _stale_substitute_frame(kind, acct)
        if sub.attrs.get("fetch_failed"):
            errors.append(f"{_UNDERSTATED_TAG}{kind}: {acct} fetch failed, no last-known-good available")
        else:
            since = sub.attrs.get("stale_since")
            logger.warning(
                f"nav: {kind} degraded for {acct} — serving last-known-good"
                + (f" (since {since})" if since else "")
            )
            errors.append(f"{kind}: {acct} degraded — served last-known-good")
        out.append(sub)
    return out


def _merge_accounts(accounts_in: list[str], new_accts: list[str]) -> None:
    """Append unique non-empty account codes from new_accts into accounts_in in place."""
    for a in new_accts:
        if a and a not in accounts_in:
            accounts_in.append(a)


def _accumulate_by_account(df, out: dict[str, float], from_df_fn, *extra_args) -> None:
    """Accumulate per-account totals into `out` by filtering `df` to each
    unique account and re-running the already-tested `from_df_fn` (one of
    `_funds_from_df` / `_positions_from_df` / `_holdings_from_df`) on that
    single-account subset.

    Deliberately reuses the exact same vectorized aggregation logic the
    firm total uses (unrealised qty!=0 gating, ticker-rescue fallback for
    holdings, etc.) instead of a parallel per-account formula — this is
    what makes `compute_firm_nav()`'s `by_account` breakdown structurally
    incapable of drifting from its own firm total: `sum(by_account) ==
    firm_total` by construction, not by convention.
    """
    if df is None or df.empty or "account" not in df.columns:
        return
    for acct in df["account"].dropna().unique():
        acct_s = str(acct)
        if not acct_s or acct_s == "TOTAL":
            continue
        sub = df[df["account"] == acct]
        chunk, _ = from_df_fn(sub, *extra_args)
        out[acct_s] = out.get(acct_s, 0.0) + chunk


async def _resolve_conn_keys() -> list[str]:
    """Return known broker account keys, falling back to conn_service when local is empty.

    2026-11-20 fix (F9 — live incident: ZG0790 was `is_active=False` for
    most of a day, and NAV silently omitted it entirely — not flagged
    understated, just absent, because this function only ever read
    conn_service's/`Connections()`'s CURRENTLY-ACTIVE registry, which
    excludes a disabled account by construction). This function's
    result (`expected_accounts`) feeds `_recover_missing_margins_
    accounts()` (via `_fetch_funds_phase`), the ONE phase with a fully
    reliable "expected but never seen" detector (see that function's
    own docstring for why margins specifically is boundary-agnostic
    here, unlike positions/holdings). A disabled account never even
    being IN `expected_accounts` meant that detector could never flag
    it — "missing-vs-zero" only works when the account is expected in
    the first place.

    Fix: union the live registry with EVERY row in the `broker_accounts`
    DB table, active or not — mirroring the existing missing-vs-zero
    convention this file already applies to individual fields (see
    `_UNDERSTATED_TAG`'s own docstring): a known account that
    contributes no data is a genuine gap, not a confirmed-empty leg,
    regardless of whether it happens to be disabled right now. The DB
    read is best-effort — any failure (DB down, import error) degrades
    to the pre-fix registry-only behavior rather than raising, since a
    best-effort "catch more gaps" check must never itself become a new
    way for NAV computation to fail.
    """
    from backend.brokers.connections import Connections
    keys = list(Connections().conn.keys())
    if not keys:
        from backend.brokers.client import is_cutover_on
        if is_cutover_on():
            from backend.brokers.client.remote_broker import list_remote_accounts
            keys = [r["account"] for r in list_remote_accounts() if r.get("account")]
    try:
        from backend.api.database import shared_async_session
        from backend.api.models import BrokerAccount
        from sqlalchemy import select as _select
        async with shared_async_session() as _sess:
            rows = (await _sess.execute(_select(BrokerAccount.account))).scalars().all()
        db_keys = [str(a) for a in rows if a]
        merged = list(keys)
        for k in db_keys:
            if k not in merged:
                merged.append(k)
        return merged
    except Exception as exc:
        logger.warning(f"nav: _resolve_conn_keys DB cross-reference failed ({exc}) — "
                        f"falling back to live-registry-only accounts")
        return keys


async def _resolve_inactive_db_accounts() -> list[str]:
    """Return every `broker_accounts.account` with `is_active = False`.

    2026-11-20 fix (F9, second half — advisor-driven correction; live
    incident: ZG0790 was `is_active=False` for most of a day). The
    `_resolve_conn_keys()` fix above closes the gap for MARGINS only
    (the one leg with an unambiguous "expected but never seen"
    detector — see `_recover_missing_margins_accounts`'s own
    docstring). Once that margins leg has a real LKG for a disabled
    account (the realistic post-F4 steady state — `_preload_db_lkg_
    cache` now covers `kind='funds'` too), the account is correctly
    merged into `accounts_in`, so a bare "is this account present at
    all" check can no longer tell positions/holdings are silently
    missing for it.

    This function closes THAT gap directly, keyed on `is_active`
    rather than on any registry-vs-DB diff: a disabled account is
    categorically never attempted by `fetch_positions()`/
    `fetch_holdings()` (conn_service's registry does not even contain
    it), so its positions/holdings legs are UNKNOWN, not a confirmed
    zero — this is the same distinction `_recover_missing_margins_
    accounts`'s own docstring draws for margins, applied here to the
    two legs that have no per-account presence signal of their own.

    Deliberately keyed on the DB's own `is_active` column, NOT on a
    diff against `Connections().conn`/`list_remote_accounts()`: the
    live registry can legitimately be transiently empty (e.g. a UDS
    blip during a conn_service restart — see
    `_loaded_accounts()`'s own `_last_known_remote_accounts` fallback
    comment), and a registry-diff-based check would then flag EVERY
    account as understated, not just the genuinely disabled one.
    `is_active` is a stable DB fact, not a live-registry snapshot.

    Best-effort — any failure (DB down, import error) degrades to an
    empty list, same fail-safe convention as `_resolve_conn_keys()`.
    """
    try:
        from backend.api.database import shared_async_session
        from backend.api.models import BrokerAccount
        from sqlalchemy import select as _select
        async with shared_async_session() as _sess:
            rows = (await _sess.execute(
                _select(BrokerAccount.account).where(BrokerAccount.is_active.is_(False))
            )).scalars().all()
        return [str(a) for a in rows if a]
    except Exception as exc:
        logger.warning(f"nav: _resolve_inactive_db_accounts failed ({exc}) — "
                        f"skipping the disabled-account understated check this cycle")
        return []


def _recover_missing_margins_accounts(
    expected_accounts: Optional[list[str]], seen: set,
    accounts_in: list[str], errors: list[str],
    by_account: Optional[dict[str, float]],
    kite_cash_by_account: Optional[dict[str, float]] = None,
) -> float:
    """Diff `expected_accounts` (every configured broker account) against
    `seen` (accounts that actually produced a margins row this phase) and
    attempt an LKG recovery for each gap.

    Exists because margins is the ONE broker-fetch shape where an
    account's contribution being silently absent is otherwise
    UNDETECTABLE by attrs alone. `_substitute_degraded_frames` (attrs-
    based) is fully reliable for margins in the SAME-process case
    (`RAMBOQ_USE_CONN_SERVICE` unset) — margins never passes through
    `_apply_backfill_to_list`'s concat, so per-account `fetch_failed`
    attrs survive intact. But under `RAMBOQ_USE_CONN_SERVICE=1` (prod),
    an empty `fetch_failed=True` per-account frame crosses the
    conn_service UDS boundary via `conn_sync.fetch_margins()`, and
    `DataFrame.attrs` is NOT guaranteed to survive that RPC
    serialization — this check is deliberately boundary-agnostic: it
    works from expected-vs-actual ACCOUNT PRESENCE instead of attrs, so
    it closes the gap regardless of whether attrs made it across. The
    `_peek("funds")` cached-closed-hours branch has the identical hole
    (a no-LKG account is simply absent from `cached_funds.rows`, with
    no `stale_accounts` entry either) — this helper covers both call
    sites.

    Every configured margins account always produces exactly one row on
    a healthy fetch (unlike positions/holdings, which can legitimately
    be flat/empty) — so "expected but never seen" unambiguously means a
    masked failure, never a legitimate empty state. No-op when
    `expected_accounts` is falsy (caller didn't resolve the account
    list — e.g. existing tests/call sites that predate this check).

    `kite_cash_by_account` (2026-12-03 fix — optional, additive):
    mutated in place with each recovered account's
    `_funds_kite_cash_from_df()` leg, the same LKG substitute frame
    `by_account` already uses, so a recovered account is not silently
    left out of the NEW Kite cash term either.
    """
    if not expected_accounts:
        return 0.0
    missing = sorted(set(expected_accounts) - seen - {"TOTAL"})
    if not missing:
        return 0.0
    from backend.brokers.broker_apis import _stale_substitute_frame
    total = 0.0
    for acct in missing:
        sub = _stale_substitute_frame("margins", acct)
        if sub.empty or sub.attrs.get("fetch_failed"):
            errors.append(
                f"{_UNDERSTATED_TAG}margins: {acct} missing from fetch result, "
                f"no last-known-good available"
            )
            continue
        chunk, accts = _funds_from_df(sub)
        total += chunk
        _merge_accounts(accounts_in, accts)
        if by_account is not None:
            _accumulate_by_account(sub, by_account, _funds_from_df)
        if kite_cash_by_account is not None:
            _accumulate_by_account(sub, kite_cash_by_account, _funds_kite_cash_from_df)
        errors.append(f"margins: {acct} degraded — served last-known-good")
    return total


def _fetch_funds_from_cache(
    cached_funds, accounts_in: list[str], errors: list[str],
    by_account: Optional[dict[str, float]],
    expected_accounts: Optional[list[str]],
    kite_cash_by_account: Optional[dict[str, float]] = None,
) -> Optional[float]:
    """Extract cash_total from an already-cached FundsResponse (the
    closed-hours branch of `_fetch_funds_phase`). Returns None on any
    internal failure so the caller falls through to the live broker path
    — mirrors the original inline try/except exactly, just extracted to
    keep `_fetch_funds_phase`'s cyclomatic complexity under the project's
    D-grade gate.

    `kite_cash_by_account` (2026-12-03 fix — optional, additive):
    mutated in place with each account's `cash − option_premium` leg
    (the sign-flipped sibling of the `cash + option_premium` leg this
    function has always computed into `by_account`) — see
    `_funds_kite_cash_from_df()`'s own docstring for why the sign
    differs. `FundsRow.cash` is the schema name for raw Kite's
    `avail opening_balance` (see `routes/funds.py`'s `_COL_MAP`), so
    this is the exact same SOD figure, just via the already-built
    response row instead of a fresh DataFrame read.
    """
    try:
        total = 0.0
        accts: list[str] = []
        for row in (cached_funds.rows or []):
            acct = str(getattr(row, "account", "") or "")
            if acct == "TOTAL":
                continue
            _raw_cash = getattr(row, "cash", None)
            cash = float(_raw_cash or 0)
            premium = float(getattr(row, "option_premium", 0) or 0)
            total += cash + premium
            if acct:
                accts.append(acct)
                if by_account is not None:
                    by_account[acct] = by_account.get(acct, 0.0) + cash + premium
                if kite_cash_by_account is not None:
                    kite_cash_by_account[acct] = (
                        kite_cash_by_account.get(acct, 0.0) + cash - premium
                    )
                # 2026-10 audit fix — sibling to the broker-path check in
                # `_fetch_funds_from_broker`: a FundsRow.cash of None
                # (the missing-vs-zero convention — see CLAUDE.md) means
                # the cached route itself never resolved a cash figure
                # for this account, not a confirmed real ₹0. Deliberately
                # NOT applied to `premium` — see `_funds_null_cash_accounts`.
                if _raw_cash is None:
                    errors.append(
                        f"{_UNDERSTATED_TAG}funds: {acct} cash figure "
                        f"missing (cached)"
                    )
        _merge_accounts(accounts_in, accts)
        _stale_accts = getattr(cached_funds, "stale_accounts", None)
        if isinstance(_stale_accts, (list, tuple, set)) and _stale_accts:
            # The funds route already froze these accounts to its own LKG
            # (see funds.py's stale_since_map) — values above are real (if
            # slightly old). Surface it (informational only — NOT
            # `_UNDERSTATED_TAG`-prefixed) so write_nav_snapshot()'s note
            # captures the degradation without skipping the write (see
            # `_UNDERSTATED_TAG`'s docstring for why a "degraded but has
            # real values" entry never blocks, only a genuinely
            # understated one does).
            errors.append(
                "funds: stale (cached) for "
                + ", ".join(sorted(str(a) for a in _stale_accts))
            )
        total += _recover_missing_margins_accounts(
            expected_accounts, set(accts), accounts_in, errors, by_account,
            kite_cash_by_account,
        )
        return total
    except Exception as e:
        logger.warning(f"nav: cached funds extraction failed ({e}) — falling through to broker")
        return None


async def _fetch_funds_from_broker(
    accounts_in: list[str], errors: list[str],
    by_account: Optional[dict[str, float]],
    expected_accounts: Optional[list[str]],
    kite_cash_by_account: Optional[dict[str, float]] = None,
) -> float:
    """Live broker margins fetch + LKG substitution + missing-account
    recovery. Extracted from `_fetch_funds_phase` to keep its own
    cyclomatic complexity under the project's D-grade gate.

    `kite_cash_by_account` (2026-12-03 fix — optional, additive): see
    `_funds_kite_cash_from_df()`'s own docstring.
    """
    from backend.brokers.broker_apis import fetch_margins
    try:
        funds_dfs = await asyncio.to_thread(fetch_margins)
        funds_dfs = _substitute_degraded_frames(funds_dfs, "margins", errors)
        total = 0.0
        # `attempted` (distinct from `seen`/`accts`, which only tracks
        # accounts that actually CONTRIBUTED a row) also counts an
        # account whose frame carries `attrs['account']` even when
        # EMPTY/failed — `_substitute_degraded_frames` already handled
        # and reported that shape, so `_recover_missing_margins_accounts`
        # must not re-flag it a second time. Only accounts with ZERO
        # trace anywhere (the UDS-attrs-lost shape) should reach the
        # recovery helper.
        attempted: set = set()
        for df in funds_dfs or []:
            _df_attrs = getattr(df, "attrs", {}) or {}
            if _df_attrs.get("account"):
                attempted.add(str(_df_attrs["account"]))
            chunk, accts = _funds_from_df(df)
            total += chunk
            attempted.update(accts)
            _merge_accounts(accounts_in, accts)
            if by_account is not None:
                _accumulate_by_account(df, by_account, _funds_from_df)
            if kite_cash_by_account is not None:
                _accumulate_by_account(df, kite_cash_by_account, _funds_kite_cash_from_df)
            # 2026-10 audit fix: `_funds_from_df` fills a missing cash
            # figure to 0.0 for arithmetic — tag it UNDERSTATED here so a
            # genuine broker-side gap (e.g. Dhan's sodLimit key absent
            # from a response that otherwise succeeded) defers the NAV
            # write instead of silently landing as a confirmed ₹0. See
            # `_funds_null_cash_accounts`'s docstring for why this is
            # scoped to cash only, not option_premium.
            for _null_acct in _funds_null_cash_accounts(df):
                errors.append(
                    f"{_UNDERSTATED_TAG}funds: {_null_acct} cash figure "
                    f"missing from broker response"
                )
        total += _recover_missing_margins_accounts(
            expected_accounts, attempted, accounts_in, errors, by_account,
            kite_cash_by_account,
        )
        return total
    except Exception as e:
        # Whole-leg failure (not a single account) — total is genuinely
        # understated (0.0), not merely degraded-but-frozen.
        errors.append(f"{_UNDERSTATED_TAG}funds: {e}")
        return 0.0


async def _fetch_funds_phase(
    accounts_in: list[str], errors: list[str],
    by_account: Optional[dict[str, float]] = None,
    expected_accounts: Optional[list[str]] = None,
    kite_cash_by_account: Optional[dict[str, float]] = None,
) -> float:
    """Fetch margin data and return cash_total; mutates accounts_in and errors.

    Market-hours gate: when both segments are closed and the funds route has a
    cached FundsResponse, extract cash_total from that without calling the broker.
    This keeps the NAV cash term consistent with what the funds route itself returns
    and avoids stale pre-settlement broker responses during the W3/W4/W5 windows.

    `by_account`, when passed, is mutated in place with each account's cash
    leg (cash + option_premium) — optional so existing callers/tests that
    only need the firm total are unaffected.

    `expected_accounts`, when passed, drives
    `_recover_missing_margins_accounts` — see its docstring for why
    margins needs this boundary-agnostic (attrs-independent) check.

    `kite_cash_by_account` (2026-12-03 fix — optional, additive):
    mutated in place with each account's `cash − option_premium` leg —
    see `_funds_kite_cash_from_df()`'s own docstring. Threaded through
    both the cached and live branches so it is populated identically
    regardless of which path served this cycle's data.
    """
    from backend.api.helpers.snapshot_gate import _any_segment_open
    from backend.api.cache import peek as _peek

    mkt_open: bool = await asyncio.to_thread(_any_segment_open)
    if not mkt_open:
        cached_funds = _peek("funds")
        if cached_funds is not None:
            total = _fetch_funds_from_cache(
                cached_funds, accounts_in, errors, by_account, expected_accounts,
                kite_cash_by_account,
            )
            if total is not None:
                return total

    return await _fetch_funds_from_broker(
        accounts_in, errors, by_account, expected_accounts, kite_cash_by_account,
    )


async def _fetch_positions_from_snapshot(
    accounts_in: list[str], errors: list[str],
    by_account: Optional[dict[str, float]] = None,
    today_realised_by_account: Optional[dict[str, float]] = None,
    positions_mtm_v4_by_account: Optional[dict[str, float]] = None,
    kite_positions_mtm_by_account: Optional[dict[str, float]] = None,
) -> float:
    """Compute the v5 `unrealised_live` leg when every segment is closed,
    using the positions route SSOT. Delegates to _positions_snapshot() from
    positions.py — the exact same path GET /api/positions uses in its
    closed-hours branch. Sibling to `_fetch_holdings_from_snapshot`
    below; never calls the live broker.

    SSOT: converts `snap.rows` into a DataFrame and routes through the
    SAME `_positions_unrealised_only_from_df` / `_accumulate_by_account`
    the live-fetch branch uses, instead of re-deriving the
    `unrealised[qty!=0]` formula inline — a second, independently-
    maintained copy of that formula is exactly the drift risk
    `_accumulate_by_account`'s own docstring exists to rule out
    (`sum(by_account) == firm_total` by construction, not by convention).

    `today_realised_by_account` (v5, optional — added alongside
    `cumulative_realized_pnl`): when passed, mutated in place with each
    account's SAME-DAY-FULL-EXIT realised leg (`_positions_realised_only_from_df`
    — `realised` summed ONLY where `quantity == 0`, see that function's
    own docstring for why it is NOT the ungated leg) — this is the SAME
    df, so computing both legs here costs one extra vectorized pass,
    never a second broker/snapshot read. Feeds
    `_fetch_realized_pnl_phase()`'s fallback/freshness-gap addition.

    `positions_mtm_v4_by_account` (2026-11-30, operator-approved
    per-account formula fix — see nav.py's module docstring): when
    passed, mutated in place with each account's OLD v4 COMBINED
    positions leg (`_positions_from_df` — `unrealised[qty!=0] +
    realised`, UNCHANGED, never reimplemented a second time). This is
    the positions term `compute_firm_nav()` uses for every NON-KITE
    account (today: Dhan/Groww) — see `_nav_account_row()`'s own
    docstring for the exact per-account branch, keyed on broker
    identity since the 2026-12-03 Kite real-cash NAV fix (previously
    keyed on `broker_pnl_history` coverage — that framing is now
    stale; coverage no longer determines which formula any account
    uses).

    `kite_positions_mtm_by_account` (2026-12-03 fix — optional,
    additive): mutated in place with each account's
    `_positions_kite_mtm_from_df()` leg. Requires `tradingsymbol` and
    `last_price` on the synthetic frame below (added alongside `pnl`)
    so the closed-hours snapshot path classifies options vs. futures
    identically to the live-fetch branch — `PositionRow` (the snapshot
    schema) already carries all four fields.
    """
    from backend.api.routes.positions import _positions_snapshot
    import pandas as pd
    try:
        snap = await _positions_snapshot()
        if snap is None:
            errors.append("positions_snapshot: no snapshot available")
            return 0.0
        rows = snap.rows or []
        if not rows:
            return 0.0
        df = pd.DataFrame([
            {
                "account": str(getattr(r, "account", "") or ""),
                "tradingsymbol": getattr(r, "tradingsymbol", "") or "",
                "quantity": getattr(r, "quantity", 0) or 0,
                "last_price": getattr(r, "last_price", 0) or 0,
                "unrealised": getattr(r, "unrealised", 0) or 0,
                "realised": getattr(r, "realised", 0) or 0,
                "pnl": getattr(r, "pnl", None),
                # `overnight_quantity`/`day_change_val` feed
                # `_kite_nonoption_term()`'s today-only-M2M branch for a
                # carried future — PositionRow carries both (no raw
                # `m2m` field on this schema; `day_change_val` is the
                # enriched, snapshot-persisted substitute).
                "overnight_quantity": getattr(r, "overnight_quantity", 0) or 0,
                "day_change_val": getattr(r, "day_change_val", None),
            }
            for r in rows
        ])
        total, accts = _positions_unrealised_only_from_df(df)
        _merge_accounts(accounts_in, accts)
        if by_account is not None:
            _accumulate_by_account(df, by_account, _positions_unrealised_only_from_df)
        if today_realised_by_account is not None:
            _accumulate_by_account(df, today_realised_by_account, _positions_realised_only_from_df)
        if positions_mtm_v4_by_account is not None:
            _accumulate_by_account(df, positions_mtm_v4_by_account, _positions_from_df)
        if kite_positions_mtm_by_account is not None:
            _accumulate_by_account(df, kite_positions_mtm_by_account, _positions_kite_mtm_from_df)
        return total
    except Exception as exc:
        errors.append(f"{_UNDERSTATED_TAG}positions_snapshot: {exc}")
        return 0.0


async def _fetch_positions_phase(
    accounts_in: list[str], errors: list[str],
    by_account: Optional[dict[str, float]] = None,
    today_realised_by_account: Optional[dict[str, float]] = None,
    positions_mtm_v4_by_account: Optional[dict[str, float]] = None,
    kite_positions_mtm_by_account: Optional[dict[str, float]] = None,
) -> float:
    """Fetch positions data and return the v5 `unrealised_live` leg
    (OPEN positions only); mutates accounts_in and errors.

    Market-hours gate (2026-10-30 fix — this phase was the one leg of
    compute_firm_nav() missing the closed-hours branch its siblings
    `_fetch_funds_phase`/`_fetch_holdings_phase` already have, so every
    cache-miss on the PUBLIC, unauthenticated `/api/auth/firm-nav` route
    called the live broker regardless of day/hour — live-reported
    repeated kite.positions 502s on a closed Saturday). `_any_segment_open()`
    is used (not the NSE-only check `_fetch_holdings_phase` uses) because
    positions span both NSE and MCX. When closed, uses the positions
    route's own closed-hours snapshot and never falls through to the
    broker on a snapshot miss — operator: "it is not supposed to do any
    broker activity ... during market close hours."

    `by_account`, when passed, is mutated in place with each account's
    `unrealised_live` leg only (v5 — `unrealised[qty!=0]`, per
    `_positions_unrealised_only_from_df`). The `realised` leg that used to
    live here under v4 (`_positions_from_df`) is dropped from this
    return value entirely — see nav.py's module docstring. It is NOT
    lost for the same-day-full-exit case: `today_realised_by_account`,
    when passed, is mutated in place with the SAME dataframes'
    same-day-full-exit realised leg (`_positions_realised_only_from_df`
    — gated to `quantity == 0`, see that function's own docstring for
    why), feeding `_fetch_realized_pnl_phase()`'s `cumulative_realized_pnl`
    term.

    `positions_mtm_v4_by_account` (2026-11-30, operator-approved
    per-account formula fix): when passed, mutated in place with each
    account's OLD v4 COMBINED positions leg (`_positions_from_df`,
    unchanged) — see `_fetch_positions_from_snapshot()`'s own docstring
    for why this feeds `compute_firm_nav()`'s per-account v4 fallback.

    `kite_positions_mtm_by_account` (2026-12-03 fix — optional,
    additive): mutated in place with each account's
    `_positions_kite_mtm_from_df()` leg — see that function's own
    docstring. Threaded through both the closed-hours snapshot branch
    and the live-fetch branch below.
    """
    from backend.api.helpers.snapshot_gate import _any_segment_open

    mkt_open: bool = await asyncio.to_thread(_any_segment_open)
    if not mkt_open:
        return await _fetch_positions_from_snapshot(
            accounts_in, errors, by_account, today_realised_by_account,
            positions_mtm_v4_by_account, kite_positions_mtm_by_account,
        )

    from backend.brokers.broker_apis import fetch_positions
    try:
        pos_dfs = await asyncio.to_thread(fetch_positions)
        pos_dfs = _substitute_degraded_frames(pos_dfs, "positions", errors)
        total = 0.0
        for df in pos_dfs or []:
            chunk, accts = _positions_unrealised_only_from_df(df)
            total += chunk
            _merge_accounts(accounts_in, accts)
            if by_account is not None:
                _accumulate_by_account(df, by_account, _positions_unrealised_only_from_df)
            if today_realised_by_account is not None:
                _accumulate_by_account(df, today_realised_by_account, _positions_realised_only_from_df)
            if positions_mtm_v4_by_account is not None:
                _accumulate_by_account(df, positions_mtm_v4_by_account, _positions_from_df)
            if kite_positions_mtm_by_account is not None:
                _accumulate_by_account(df, kite_positions_mtm_by_account, _positions_kite_mtm_from_df)
        return total
    except Exception as e:
        errors.append(f"{_UNDERSTATED_TAG}positions: {e}")
        return 0.0


async def _fetch_holdings_from_snapshot(
    accounts_in: list[str], errors: list[str],
    by_account: Optional[dict[str, float]] = None,
) -> float:
    """Compute holdings_mtm when NSE is closed using the holdings route SSOT.

    Delegates to _holdings_snapshot() from holdings.py — the exact same path
    that GET /api/holdings uses in its closed-hours branch. Ensures firm NAV
    and the holdings grid cur_val always agree (true SSOT, no duplicate SQL).
    """
    from backend.api.routes.holdings import _holdings_snapshot
    try:
        snap = await _holdings_snapshot()
        if snap is None:
            # `_holdings_snapshot()` returns None for BOTH "no snapshot
            # exists yet" (legitimately empty) AND "the DB query failed"
            # (per its own docstring — `_query_holdings_snapshot_rows()`
            # catches its own exceptions and returns None) — the two are
            # conflated at the source, indistinguishable here. Flagged
            # via `errors` for visibility, but deliberately NOT tagged
            # `_UNDERSTATED_TAG`:
            #   1. Tagging it would make write_nav_snapshot() skip EVERY
            #      day for a genuinely zero-holdings firm/account
            #      (harmless empty book), not just genuine failures —
            #      the false-positive rate would be too high given the
            #      two cases are conflated.
            #   2. A DB that's actually down at the 23:45 IST write
            #      moment will ALSO fail the write itself (`s.execute`
            #      below raises), which DOES propagate as an exception
            #      out of `write_nav_snapshot()` and hits the existing,
            #      well-tested exception-based retry path in
            #      `_run_nav_compute_once` (background.py pops the
            #      `nav_done` latch on any exception already) — so a
            #      real DB outage still self-heals via that path even
            #      without tagging this specific read as understated.
            errors.append("holdings_snapshot: no snapshot available")
            return 0.0
        total = 0.0
        for row in (snap.rows or []):
            cur = float(getattr(row, "cur_val", 0) or 0)
            total += cur
            acct = str(getattr(row, "account", "") or "")
            _merge_accounts(accounts_in, [acct] if acct else [])
            if by_account is not None and acct:
                by_account[acct] = by_account.get(acct, 0.0) + cur
        return total
    except Exception as exc:
        errors.append(f"{_UNDERSTATED_TAG}holdings_snapshot: {exc}")
        return 0.0


async def _fetch_holdings_phase(
    accounts_in: list[str], errors: list[str], ticker,
    by_account: Optional[dict[str, float]] = None,
) -> float:
    """Fetch holdings data and return holdings_mtm; mutates accounts_in and errors.

    NSE closed → _fetch_holdings_from_snapshot (daily_book via _holdings_snapshot SSOT).
    NSE open   → live broker fetch; cur_val is current during the session.

    `by_account` propagates through both branches — mutated in place with
    each account's holdings M2M leg when passed.
    """
    from backend.api.helpers.snapshot_gate import is_exchange_closed_now
    try:
        if is_exchange_closed_now("NSE"):
            # Positional-arg call preserved exactly (no by_account) when the
            # caller didn't ask for a breakdown — keeps existing call-site
            # assertions (accounts_in, errors) intact in tests.
            if by_account is not None:
                return await _fetch_holdings_from_snapshot(accounts_in, errors, by_account)
            return await _fetch_holdings_from_snapshot(accounts_in, errors)

        from backend.brokers.broker_apis import fetch_holdings
        hold_dfs = await asyncio.to_thread(fetch_holdings)
        hold_dfs = _substitute_degraded_frames(hold_dfs, "holdings", errors)
        total = 0.0
        for df in hold_dfs or []:
            chunk, accts = _holdings_from_df(df, ticker)
            total += chunk
            _merge_accounts(accounts_in, accts)
            if by_account is not None:
                _accumulate_by_account(df, by_account, _holdings_from_df, ticker)
        return total
    except Exception as e:
        errors.append(f"{_UNDERSTATED_TAG}holdings: {e}")
        return 0.0


# ---------------------------------------------------------------------------
# v5: cumulative realized P&L + net cash flows
# ---------------------------------------------------------------------------

async def _resolve_net_cash_flows(account: str, as_of_date: date) -> float:
    """v5 forward-ready extension point for real investor capital
    deposit/withdrawal tracking. ALWAYS returns 0.0 today — there is no
    real deposit/withdrawal ledger data to read yet (confirmed via a live
    prod query of `broker_pnl_history`'s `report_type='ledger'` rows,
    2026-11-30: every row observed is a routine margin block/reversal,
    net-obligation/net-settlement voucher, or broker charge — NOT an LP
    capital deposit or withdrawal).

    IMPORTANT, honesty flag: the ledger DOES contain at least one row
    whose `raw_row->>'particulars'` reads "Funds auto-settled to the
    primary bank account ..." — a real CASH-LEAVING-THE-ACCOUNT event.
    This is a routine broker-side auto-settlement (money that was never
    "deployed" moving back to the linked bank account), not a
    discretionary LP capital withdrawal — but it IS a real cash flow this
    stub does not yet classify or account for. Do NOT read this
    docstring as "no cash-movement rows exist in the ledger"; read it as
    "no rows have been identified as INVESTOR CAPITAL flows, and no
    parsing/classification logic exists yet to tell the two apart."

    Future wiring point (NOT implemented here, deliberately — a
    FIFO-matching or ledger-classification engine is a separate feature
    with real accounting-correctness risk, out of scope for this
    change): `backend/api/models.py`'s `BrokerPnlHistory`
    (`report_type='ledger'`) rows, keyed by `account` (masked —
    `mask_account(account)`) and `trade_date` <= `as_of_date`, with
    `raw_row->>'particulars'` classified into "LP capital deposit" /
    "LP capital withdrawal" / "routine broker/settlement activity" (the
    auto-settlement row above would need a real operator decision on
    which bucket it belongs in). Async signature chosen (even though
    today's body does no I/O) so this function's call sites never need a
    signature change once that classification logic lands.

    Deliberately `float`, not `Decimal` — nav.py's existing convention
    (`_funds_from_df`, `_positions_from_df`, `_holdings_from_df`, etc.)
    is uniformly `float` throughout; introducing `Decimal` for only this
    one term would force every downstream `nav = ... + cash_flows_net`
    addition to either coerce types or risk a `TypeError`, for no
    present benefit (there is no real monetary value flowing through
    this term yet).
    """
    return 0.0


async def _fetch_pnl_coverage() -> "tuple[Optional[dict[str, float]], dict[str, Optional[date]]]":
    """Returns `(cumulative_by_masked_account, latest_coverage_end_by_masked_account)`
    from `broker_pnl_history` (`report_type='pnl'` rows) — the two pieces
    `_fetch_realized_pnl_phase()` needs to decide, per account, whether it
    has real historical realized-P&L coverage and how fresh it is.

    `cumulative_by_masked_account` is `None` ONLY when the underlying
    `get_accumulated_pnl()` CALL ITSELF raised (e.g. the local DB is
    unreachable this cycle) — a genuine, transient FETCH FAILURE. This is
    deliberately distinct from `{}` (the query ran fine and returned zero
    groups — the real, current, PERMANENT state for a broker with no
    `broker_pnl_history` sync at all, e.g. every Dhan/Groww account
    today): `_fetch_realized_pnl_phase()` treats `None` as "coverage is
    UNKNOWN this cycle" (every account falls back to the v4 formula AND
    is flagged understated — a real degradation, recoverable next cycle)
    and treats `{}` as "coverage is CONFIRMED absent for every account"
    (every account falls back to the v4 formula with NO understated flag
    — the deliberate, equally-valid per-account formula choice described
    in nav.py's module docstring, not a degradation at all). Collapsing
    these two into one shape (as an earlier version of this function did)
    would make a single transient DB hiccup silently behave exactly like
    a permanent "this broker has no history" state — including skipping
    the understated flag on what is actually a real, if temporary, data
    gap.

    `cumulative_by_masked_account` reuses
    `backend.api.algo.pnl_history.get_accumulated_pnl()` verbatim (called
    with NO account/instrument_type/symbol_root/expiry/broker filter, so
    one call covers every synced account+broker) rather than re-deriving
    a `SUM(realized_pnl)` query here — that function's own docstring
    documents in detail why a bare SUM across every matching row
    double-counts a re-pulled month; its `_pnl_ranked_latest_subquery()`
    dedup ("latest `pull_range_end` wins per (account, segment, symbol,
    expiry, pull_range_start), then sum across the resulting rows") is
    the ONLY correct aggregation and must never be reimplemented a
    second time here.

    `use_local_session=True` is passed explicitly (not left at the
    default) — `get_accumulated_pnl()`'s default resolves through
    `resolve_pnl_history_session_factory()`, which on a DEV branch with
    the cross-DB flag enabled reads PROD's `broker_pnl_history` table.
    NAV must always reflect the account this process's own branch is
    actually running against, never a different branch's table — the
    same reasoning `reconcile_against_daily_book()` already documents
    for its own `use_local_session=True` call.

    `latest_coverage_end_by_masked_account` is a SEPARATE, lightweight
    `MAX(pull_range_end)` query grouped by account — intentionally NOT
    routed through `_pnl_ranked_latest_subquery()`'s dedup machinery,
    because a plain MAX is correct with or without dedup (a duplicate
    row for an already-covered month can only ever share, never exceed,
    the real latest `pull_range_end` for that month) and reusing the
    dedup subquery here would duplicate the exact query shape
    `get_accumulated_pnl()` already runs, for a value that doesn't need
    it. Used by `_fetch_realized_pnl_phase()` to decide whether today's
    day-scoped realised needs to be folded in on top of the historical
    sum (coverage ends before today) or is already included in a
    same-day sync (coverage reaches today or later).

    The TWO queries fail independently and asymmetrically (see the
    `None`-vs-`{}` distinction above): the first query (cumulative sum)
    raising returns `None` for the first element — a genuine fetch
    failure. The second query (freshness) raising is logged but does NOT
    change the first element's shape; it only leaves `latest_end` as
    `{}`, which `_fetch_realized_pnl_phase()`'s per-account resolution
    already treats as "freshness unknown, assume stale" for any account
    that DOES have confirmed coverage from the first query.
    """
    cumulative: dict[str, float] = {}
    try:
        from backend.api.algo.pnl_history import get_accumulated_pnl
        accum = await get_accumulated_pnl(use_local_session=True)
        for (acct, _seg, _itype, _root, _exp), val in accum["groups"].items():
            cumulative[acct] = cumulative.get(acct, 0.0) + float(val or 0.0)
    except Exception as exc:
        logger.warning(
            f"nav: get_accumulated_pnl failed ({exc}) — realized P&L "
            f"coverage is UNKNOWN this cycle; every account falls back "
            f"to the v4 formula and is flagged understated"
        )
        return None, {}

    latest_end: dict[str, Optional[date]] = {}
    try:
        from sqlalchemy import select, func
        from backend.api.models import BrokerPnlHistory
        from backend.api.database import async_session
        async with async_session() as session:
            rows = (await session.execute(
                select(BrokerPnlHistory.account, func.max(BrokerPnlHistory.pull_range_end))
                .where(BrokerPnlHistory.report_type == "pnl")
                .group_by(BrokerPnlHistory.account)
            )).all()
        for acct, max_end in rows:
            latest_end[acct] = max_end
    except Exception as exc:
        # Cumulative sum above may still be good — only freshness is
        # unknown. `_fetch_realized_pnl_phase()` treats a missing
        # latest_end entry as "assume stale" (adds today's realised on
        # top), which risks a rare double-count over silently dropping a
        # real gap — the same "never silently lose realized P&L" bias
        # the rest of this module's design follows.
        logger.warning(f"nav: broker_pnl_history freshness query failed ({exc})")

    return cumulative, latest_end


def _count_missing_trading_sessions(coverage_end: date, today: date) -> int:
    """Counts dates STRICTLY between `coverage_end` and `today`
    (exclusive of both ends) that are trading days — i.e. the number of
    real sessions `broker_pnl_history`'s coverage has not yet reached,
    EXCLUDING `today` itself (today's gap is always covered separately
    by `today_realised_by_account`'s fallback leg).

    Deliberately weekday-only (`is_trading_day(d)` called with NO
    `holiday_set`/`exchange`/`now` — see that function's own docstring:
    omitting all three keeps it a pure, synchronous, zero-I/O calendar
    check that never probes the broker). A real NSE/MCX holiday inside
    the gap is therefore still counted as a "missing session" here —
    a KNOWN, accepted imprecision (this under-reports the freshness as
    slightly better than it would be with the real holiday calendar,
    on the ~15 holiday-days/year this can occur), chosen over the much
    more common and more severe false-positive this replaces: a bare
    calendar-day subtraction flagged `_UNDERSTATED_TAG` on EVERY single
    Monday (and every day after a multi-day holiday break), even though
    no trading session was actually missed over a weekend. The
    direction of the remaining imprecision (count a holiday that never
    traded) matches this module's "never silently lose realized P&L"
    bias — it occasionally OVER-flags understated on a holiday rather
    than ever silently under-counting a genuine gap.
    """
    from backend.shared.helpers.date_time_utils import is_trading_day
    from datetime import timedelta

    count = 0
    d = coverage_end + timedelta(days=1)
    while d < today:
        if is_trading_day(d):
            count += 1
        d += timedelta(days=1)
    return count


async def _fetch_realized_pnl_phase(
    accounts_in: list[str], errors: list[str],
    today_realised_by_account: dict[str, float],
    by_account: Optional[dict[str, float]] = None,
    *, today: date,
    expected_accounts: Optional[list[str]] = None,
    covered_by_account: Optional[dict[str, bool]] = None,
) -> float:
    """v5's `cumulative_realized_pnl` term — the NEVER-LOST, firm-wide
    realized P&L per account, the fix for the GOLD26NOV125000PE-style
    defect described in nav.py's module docstring.

    `covered_by_account` (2026-11-30, operator-approved per-account
    formula fix): when passed, mutated in place with each account's
    resolved COVERED boolean — True when that account has real
    `broker_pnl_history` coverage (the v5 formula, cash excluded, is
    correct for it) and False when it does not (the account's `nav`
    must instead use the OLD v4 formula — cash included — computed by
    `compute_firm_nav()` from `positions_mtm_v4_by_account`/`cash_by_acct`/
    `hold_by_acct`; see nav.py's module docstring for why: WITHOUT this
    per-account branch, an account with no realized-P&L history sync
    would permanently and silently lose any realized P&L the moment its
    closed position rolls off the live broker fetch — the exact
    regression this fix exists to prevent). The value returned by this
    function (and written into `by_account`) is ALWAYS populated for
    every account regardless of `covered` — it remains a genuine,
    correctly-computed informational figure (either the real
    broker_pnl_history-backed total, or just today's realised leg) even
    for an account whose `nav` is ultimately driven by the v4 fallback
    instead.

    `expected_accounts` (optional — `compute_firm_nav()` passes the SAME
    `expected_accounts` the funds phase already resolves): a synced
    `broker_pnl_history` record is a PERSISTED DB fact, entirely
    independent of whether today's live broker fetch for that account
    succeeded. Scoping this phase to `accounts_in` ALONE would mean a
    transient full-outage account (margins/positions/holdings ALL
    failed, no LKG anywhere — the account never makes it into
    `accounts_in` at all) silently drops its ENTIRE historical realized
    P&L from NAV too, even though that figure sits safely in the DB and
    has nothing to do with today's broker call. This phase therefore
    iterates the UNION of `accounts_in` and `expected_accounts`, merging
    any account found ONLY via `expected_accounts` into `accounts_in` in
    place (mirroring `_recover_missing_margins_accounts()`'s own
    precedent for the identical reason) so it still gets a proper
    `by_account` entry and `sum(by_account) == nav` keeps holding by
    construction. When `expected_accounts` is not passed (existing
    call-site contract, e.g. direct-call tests), behaviour is unchanged
    — scoped to `accounts_in` only.

    Per account (the iteration set described above, the authoritative
    contributed to so far):

      1. Resolve coverage via `_fetch_pnl_coverage()` (called once, not
         per account). An account's masked form must be UNIQUELY present
         in `cumulative_by_masked_account` — see the mask-collision guard
         below.
      2. COVERED (masked form present, no collision):
         - `max_end >= today` → a same-day sync already reached today;
           the historical sum already includes today's realised, so it
           is used AS-IS (adding `today_realised_by_account` on top would
           double-count).
         - `max_end < today` (the common case — Kite Console sync runs
           periodically, never intraday-live) → the SAME-DAY-FULL-EXIT
           realised leg (from the SAME positions fetch, via
           `_positions_realised_only_from_df` — `realised` summed ONLY
           where `quantity == 0`, NEVER the ungated leg; see that
           function's own docstring for the double-count it specifically
           avoids) is folded in on top of the historical sum. Any
           TRADING SESSION strictly between `max_end` and `today`
           (weekday-only check, `_count_missing_trading_sessions()`) has
           no realized P&L source at all (not covered by history, not
           covered by "today's" fallback — and neither is any PARTIAL
           exit on a still-OPEN position, gated out for the
           double-count reason above) — flagged `_UNDERSTATED_TAG`,
           never silently absorbed. This account is still `covered=True`
           — the gap is in FRESHNESS, not in whether coverage exists at
           all.
         - `max_end` unknown (the freshness query itself failed) →
           treated like `max_end < today` — see `_fetch_pnl_coverage()`'s
           own docstring for why "assume stale" is the safer default
           direction here.
      3. NO COVERAGE AT ALL (no `broker_pnl_history` rows for this
         account's masked form — today: every Dhan/Groww account,
         confirmed via a live prod query; see nav.py's module docstring)
         → `covered=False`. This NO LONGER changes which formula drives
         `nav` for ANY account (that is `_resolve_broker_kind_for_account()`'s
         job alone, since the 2026-12-03 Kite real-cash NAV fix — see
         nav.py's module docstring). `covered=False` here is NOT flagged
         `_UNDERSTATED_TAG` for this reason (2026-11-30, operator-
         approved). This function's own return value for such an
         account is still today's day-scoped realised leg only —
         correct, informational, feeding `by_account[acct]
         ["cumulative_realized_pnl"]` for display only.
      4. COVERAGE QUERY FAILED (the `get_accumulated_pnl()` call itself
         raised this cycle — `_fetch_pnl_coverage()` returns `None` for
         `cumulative_by_masked_account`; see that function's own
         docstring for why this is distinct from case 3) → every account
         is treated as `covered=False`, same as case 3, BUT this IS
         flagged `_UNDERSTATED_TAG` — a genuine, transient fetch
         failure, not a deliberate per-broker choice. This still has no
         effect on which formula drives `nav`.

    Mask-collision guard: `BrokerPnlHistory.account` stores only the
    MASKED form (`mask_account()` is not idempotent and not guaranteed
    injective outside a fully-populated `register_accounts()` registry —
    see that function's own docstring for the ordinal-disambiguator it
    applies once 2+ accounts share a broker-letter prefix). If two
    DISTINCT raw accounts in `accounts_in` mask to the IDENTICAL string
    this cycle (e.g. the registry hasn't been populated yet), there is
    no way to attribute a `broker_pnl_history` row to the correct one of
    them — both are treated as `covered=False` (v4 fallback) AND flagged
    `_UNDERSTATED_TAG` (this is a genuine ambiguity, not a deliberate
    "this broker has no history" choice — unlike case 3 above, case 3
    is never flagged).

    `by_account`, when passed, is mutated in place with each account's
    resolved `cumulative_realized_pnl` value (informational — see
    `covered_by_account` above for which formula actually drives `nav`).
    """
    from backend.shared.helpers.utils import mask_account

    cumulative_by_mask, latest_end_by_mask = await _fetch_pnl_coverage()
    coverage_query_failed = cumulative_by_mask is None
    if coverage_query_failed:
        cumulative_by_mask = {}

    # Union with expected_accounts — see this function's own docstring
    # for why a realized-P&L-history lookup must not depend on today's
    # live broker fetch having succeeded. `_merge_accounts` matches
    # `_recover_missing_margins_accounts()`'s own precedent exactly.
    for _acct in (expected_accounts or []):
        if _acct and _acct != "TOTAL" and _acct not in accounts_in:
            _merge_accounts(accounts_in, [_acct])

    colliding_masks = _rpp_colliding_masks(accounts_in, mask_account)

    total = 0.0
    for acct in accounts_in:
        if not acct or acct == "TOTAL":
            continue
        today_leg = float(today_realised_by_account.get(acct, 0.0) or 0.0)
        acct_total, covered = _rpp_resolve_account_total(
            acct, today_leg, mask_account, colliding_masks,
            cumulative_by_mask, latest_end_by_mask, today, errors,
            coverage_query_failed,
        )
        total += acct_total
        if by_account is not None:
            by_account[acct] = by_account.get(acct, 0.0) + acct_total
        if covered_by_account is not None:
            covered_by_account[acct] = covered

    return total


def _rpp_colliding_masks(accounts_in: list[str], mask_account) -> set:
    """Builds the set of masked forms shared by 2+ distinct accounts in
    `accounts_in` this cycle — extracted from `_fetch_realized_pnl_phase`
    purely to keep that function's own cyclomatic complexity under the
    project's radon D-grade gate; no behaviour split from what that
    function's own docstring describes."""
    mask_counts: dict[str, int] = {}
    for acct in accounts_in:
        if not acct or acct == "TOTAL":
            continue
        try:
            m = mask_account(acct)
        except Exception:
            m = acct
        mask_counts[m] = mask_counts.get(m, 0) + 1
    return {m for m, n in mask_counts.items() if n > 1}


def _rpp_resolve_account_total(
    acct: str, today_leg: float, mask_account, colliding_masks: set,
    cumulative_by_mask: dict, latest_end_by_mask: dict, today: date,
    errors: list[str], coverage_query_failed: bool = False,
) -> "tuple[float, bool]":
    """Resolves ONE account's `cumulative_realized_pnl` contribution AND
    its `covered` boolean — extracted from `_fetch_realized_pnl_phase`'s
    per-account loop purely to keep that function's own cyclomatic
    complexity under the project's radon D-grade gate; no behaviour
    split from what that function's own docstring describes
    (covered/no-coverage/mask-collision/query-failure resolution, the
    freshness-gap understated tag).

    Returns `(value, covered)`. `value` is ALWAYS a correctly-computed
    informational figure, regardless of `covered` — it is what
    `compute_firm_nav()` writes into `by_account[acct]
    ["cumulative_realized_pnl"]` for display. `covered` itself is STILL
    computed and returned (feeds `_nav_account_row()`'s unused-but-kept
    parameter and the realized-pnl understated-flagging logic above),
    but it is NO LONGER what decides which formula drives that
    account's `nav` — since the 2026-12-03 Kite real-cash NAV fix, that
    is `_resolve_broker_kind_for_account()` alone (see nav.py's module
    docstring's "Kite real-cash NAV fix" section for why).

    2026-11-30 (operator-approved): the "no broker_pnl_history coverage"
    case — a genuine, deliberate, currently-permanent per-account state
    for any broker with no historical P&L sync (today: Dhan/Groww) — no
    longer appends an `_UNDERSTATED_TAG` entry. An earlier version of
    this function flagged it every cycle, which permanently disabled
    `write_nav_snapshot()`'s never-poison-a-clean-row freeze for any firm
    with an uncovered broker — this was a real defect in that earlier
    version, not the deliberate behaviour. A GENUINE ambiguity (mask
    collision) or a GENUINE transient failure (the coverage query itself
    raised this cycle) still gets flagged — see the two branches below.
    """
    try:
        masked = mask_account(acct)
    except Exception:
        masked = acct

    if masked in colliding_masks:
        # Genuine ambiguity, not a deliberate per-broker choice — two
        # distinct accounts share one masked form this cycle, so a
        # broker_pnl_history row cannot be safely attributed to either.
        # Falls back to the v4 formula (via `covered=False`) exactly
        # like "no coverage" below, but IS flagged — this is a real,
        # if rare, data-integrity gap that should self-resolve once the
        # account-mask registry is populated.
        errors.append(
            f"{_UNDERSTATED_TAG}realized_pnl: {acct} shares an identical "
            f"masked account form with another active account (mask "
            f"registry not populated this cycle) — only today's realized "
            f"P&L is included; prior realized gains/losses are not "
            f"reflected in cumulative_realized_pnl"
        )
        return today_leg, False

    if masked not in cumulative_by_mask:
        if coverage_query_failed:
            # The coverage query itself raised this cycle — a genuine,
            # transient fetch failure (see `_fetch_pnl_coverage()`'s own
            # docstring for the `None`-vs-`{}` distinction). Flagged,
            # unlike the deliberate "no coverage at all" case below.
            errors.append(
                f"{_UNDERSTATED_TAG}realized_pnl: {acct} broker_pnl_history "
                f"coverage query failed this cycle — only today's realized "
                f"P&L is included; prior realized gains/losses are not "
                f"reflected in cumulative_realized_pnl"
            )
        # else: no broker_pnl_history coverage at all for this account —
        # the deliberate, equally-valid v4-fallback formula choice (see
        # nav.py's module docstring). Never flagged understated for this
        # reason alone.
        return today_leg, False

    base = cumulative_by_mask[masked]
    max_end = latest_end_by_mask.get(masked)
    if max_end is not None and max_end >= today:
        return base, True

    if max_end is not None:
        missing_sessions = _count_missing_trading_sessions(max_end, today)
        if missing_sessions > 0:
            errors.append(
                f"{_UNDERSTATED_TAG}realized_pnl: {acct} broker_pnl_history "
                f"coverage ends {max_end.isoformat()}, {missing_sessions} "
                f"trading session(s) between then and today are not yet "
                f"synced and are not reflected in NAV"
            )
    return base + today_leg, True


def _nav_account_row(
    acct: str, cash: float, unrealised_live: float, holdings_mtm: float,
    cumulative_realized_pnl: float, cash_flows_net: float,
    positions_mtm_v4: float, covered: bool,
    broker_kind: str = "kite",
    kite_cash: float = 0.0, kite_positions_mtm: float = 0.0,
) -> dict:
    """Builds ONE account's `by_account` row — extracted from
    `compute_firm_nav()` purely to keep that function's own cyclomatic
    complexity under the project's radon D-grade gate.

    2026-12-03 (Kite real-cash NAV fix — see nav.py module docstring's
    "Kite real-cash NAV fix" section for the full defect and live
    before/after numbers; SUPERSEDES the 2026-11-30 `covered`-keyed
    branch below for which FORMULA drives `nav` — `covered` is kept as
    a parameter purely because `compute_firm_nav()` still needs it for
    the UNRELATED realized-pnl understated-flagging logic, and the
    `"v5"` tag string is UNCHANGED so existing route/test consumers
    that branch on it need no change):

      - `broker_kind == "kite"` → `holdings_mtm + kite_positions_mtm +
        kite_cash`, where `kite_cash` is
        `_funds_kite_cash_from_df()`'s `opening_balance −
        option_premium` and `kite_positions_mtm` is
        `_positions_kite_mtm_from_df()`'s per-row classified leg
        (`quantity × last_price` for options, `pnl` ungated for
        everything else). `cumulative_realized_pnl`/`cash_flows_net`
        no longer drive `nav` for ANY account — see the module
        docstring for why relying on the Console-synced
        `cumulative_realized_pnl` figure in place of real cash was
        Defect A. Tagged `"v5"` (string unchanged; its MEANING changed).
      - `broker_kind != "kite"` (today: Dhan/Groww) → UNCHANGED, the
        exact pre-fix v4 formula, verbatim: `cash + positions_mtm_v4 +
        holdings_mtm`, where `positions_mtm_v4` is
        `_positions_from_df`'s `unrealised[qty!=0] + realised`
        (ungated) combined leg. Tagged `"v4_fallback"`.

    Every informational field (`cash`, `pos_m2m`=`unrealised_live`,
    `holdings_mtm`, `cumulative_realized_pnl`, `cash_flows_net`) is
    returned UNCONDITIONALLY, regardless of branch — an operator
    inspecting `by_account` can see every component either way; only
    the final `nav` value (and the `nav_formula` tag) differ by branch.

    `nav_cash`/`nav_positions` (2026-12-04 addition, coordinator-
    requested decomposition): the EXACT two terms THIS row's own `nav`
    was actually built from, broker-agnostic by name so a consumer can
    always verify `nav == nav_cash + nav_positions + holdings_mtm`
    without branching on `nav_formula` itself — for a Kite row these
    ARE `kite_cash`/`kite_positions_mtm`; for a non-Kite row they ARE
    `cash`/`positions_mtm_v4`. Unlike `cash`/`pos_m2m` above (which stay
    fixed informational aggregates regardless of branch, so a Kite
    row's `cash`/`pos_m2m` deliberately do NOT sum to `nav` — see those
    fields' own docstrings), `nav_cash`/`nav_positions` DO always sum to
    `nav` alongside `holdings_mtm`, by construction.
    """
    if broker_kind == "kite":
        nav_cash = kite_cash
        nav_positions = kite_positions_mtm
        formula = "v5"
    else:
        nav_cash = cash
        nav_positions = positions_mtm_v4
        formula = "v4_fallback"
    nav_value = holdings_mtm + nav_positions + nav_cash
    return {
        "cash": round(cash, 2),
        "pos_m2m": round(unrealised_live, 2),
        "holdings_mtm": round(holdings_mtm, 2),
        "cumulative_realized_pnl": round(cumulative_realized_pnl, 2),
        "cash_flows_net": round(cash_flows_net, 2),
        "nav": round(nav_value, 2),
        "nav_formula": formula,
        "nav_cash": round(nav_cash, 2),
        "nav_positions": round(nav_positions, 2),
    }


async def compute_firm_nav() -> dict:
    """Return today's NAV plus the breakdown components — firm-level AND
    per-account. Kite real-cash formula, PER-ACCOUNT, keyed on broker
    IDENTITY (2026-12-03/04 fix) — see nav.py's module docstring's
    "Kite real-cash NAV fix" section for the full rationale, the two
    defects it fixes, and why keying on `broker_pnl_history` coverage
    (the 2026-11-30 design) was itself part of Defect A.

    Per-account branching (the actual fix): each account's OWN `nav`
    contribution uses the Kite real-cash formula (`holdings_mtm +
    kite_positions_mtm + kite_cash`) when `_resolve_broker_kind_for_account()`
    resolves it as Kite, or the OLD v4 formula (cash included, byte-
    identical, unchanged) otherwise — see `_nav_account_row()`'s own
    docstring for the exact two formulas. The firm-wide `nav` is the
    SUM of each account's own, correctly-chosen `nav` — not a separate
    firm-level formula — so `sum(row.nav for row in by_account.values())
    == nav` holds by construction, across BOTH branches at once.

    Shape:
        {
          "nav":                    float,  # Σ by_account[...]["nav"] — see above
          "cash_total":             float,  # INFORMATIONAL aggregate — broker
                                             # cash_sod + option_premium, summed
                                             # across ALL accounts regardless of
                                             # which formula drove their own `nav`
                                             # — NEVER load-bearing for `nav` for
                                             # ANY account, Kite included
          "positions_mtm":          float,  # INFORMATIONAL aggregate — Σ
                                             # unrealised_live (OPEN positions only)
          "holdings_mtm":           float,  # unchanged — Σ holding.cur_val
          "cumulative_realized_pnl": float, # INFORMATIONAL aggregate — see
                                             # _fetch_realized_pnl_phase; never
                                             # load-bearing for `nav` for any account
          "cash_flows_net":          float, # INFORMATIONAL aggregate — always
                                             # 0.0 today, see _resolve_net_cash_flows
          "accounts":        list[str],   # which broker codes contributed
          "errors":          list[str],   # per-account failures (non-blocking)
          "understated":     list[str],   # subset of errors that make "nav" wrong
          "by_account": {
              "<account_code>": {
                  "cash": float,            # informational, see above — does
                                             # NOT sum to this row's own nav
                  "pos_m2m": float,         # unrealised_live only — informational,
                                             # does NOT sum to this row's own nav
                  "holdings_mtm": float,
                  "cumulative_realized_pnl": float,  # informational
                  "cash_flows_net": float,            # informational
                  "nav": float,             # THIS account's own formula — see
                                             # _nav_account_row()
                  "nav_formula": str,       # "v5" or "v4_fallback" — which
                                             # formula produced this row's `nav`
                                             # (STRING unchanged from 2026-11-30;
                                             # "v5"'s MEANING changed 2026-12-03)
                  "nav_cash": float,        # ADDITIVE (2026-12-04) — the real
                                             # cash term this row's nav used
                  "nav_positions": float,   # ADDITIVE (2026-12-04) — the real
                                             # positions term this row's nav used
                                             # nav == nav_cash + nav_positions +
                                             # holdings_mtm, UNIVERSALLY, both branches
              }, ...
          },
        }

    Every pre-v5 key is UNCHANGED IN NAME (callers reading `.get("nav")` /
    `.get("cash_total")` / etc., or `by_account[...]["cash"/"pos_m2m"/
    "holdings_mtm"/"nav"]`, need no SIGNATURE change). The top-level
    `cash_total`/`positions_mtm`/`by_account[...]["cash"/"pos_m2m"]` keys
    are INFORMATIONAL AGGREGATES ONLY — they do not, by themselves, tell
    you which formula drove any given account's `nav`, and for a Kite
    row they do NOT sum to that row's own `nav` at all anymore (use
    `nav_cash`/`nav_positions` for that). `cumulative_realized_pnl`,
    `cash_flows_net`, `nav_formula`, `nav_cash` and `nav_positions` are
    additive keys not read by any pre-2026-11-30 consumer — but at least
    two KNOWN consumers of the OLDER cash/pos_m2m-sums-to-nav assumption
    (`PerformancePage.svelte`'s NAV grid, `pulseColumns.js:
    mkNavBreakdownCols()`) have NOT yet been updated to read the new
    fields as of this writing — see the dated CLAUDE.md entry.

    Each broker-account call is wrapped in its own try/except so a
    single offline broker doesn't break the whole snapshot. The
    `errors` list surfaces what was excluded; the `accounts` list
    is the inverse (what WAS included).

    `by_account` is the SSOT for every per-account NAV consumer
    (PerformancePage's NAV grid via `GET /api/nav/by-account`, and — by
    extension — the dashboard chip and NavCard, which all read the same
    `compute_firm_nav()` call). It is built by `_accumulate_by_account()`
    re-running the SAME per-account-filtered `_funds_from_df` /
    `_positions_unrealised_only_from_df` / `_positions_from_df` (v4) /
    `_holdings_from_df` / `_funds_kite_cash_from_df` /
    `_positions_kite_mtm_from_df` calls the firm-level aggregates use,
    plus `_fetch_realized_pnl_phase()`'s own per-account resolution, so
    `sum(row.nav for row in by_account.values()) == nav` holds by
    construction (module-level invariant test:
    `backend/tests/test_nav_by_account.py`).

    Vectorized via Polars — each per-account DataFrame is converted
    once with pl.from_pandas() and aggregated with .sum() expressions
    instead of .iterrows() (~50-100× faster on typical 5-account frames).
    """
    from backend.brokers.kite_ticker import get_ticker as _get_ticker
    from backend.shared.helpers.date_time_utils import timestamp_indian

    today = timestamp_indian().date()

    _ticker = _get_ticker()
    accounts_in: list[str] = []
    errors: list[str] = []
    cash_by_acct: dict[str, float] = {}
    unrealised_by_acct: dict[str, float] = {}
    today_realised_by_acct: dict[str, float] = {}
    hold_by_acct: dict[str, float] = {}
    # v4 fallback leg (2026-11-30, operator-approved) — the OLD combined
    # positions_mtm (`unrealised[qty!=0] + realised`, ungated), per
    # account. Used ONLY for a non-Kite account (today: Dhan/Groww) —
    # see `_nav_account_row()`'s own docstring.
    positions_mtm_v4_by_acct: dict[str, float] = {}
    # Kite real-cash NAV fix (2026-12-03) — see nav.py module
    # docstring's "Kite real-cash NAV fix" section. Populated ONLY for
    # the two legs that need Kite-specific treatment; every other
    # account's dict entry stays absent (defaults to 0.0 below), which
    # is harmless since a non-Kite account's `nav` never reads these.
    kite_cash_by_acct: dict[str, float] = {}
    kite_positions_mtm_by_acct: dict[str, float] = {}

    # 2026-09-27 council audit: previously called for its registry-
    # populating side-effect only and the result discarded — now also
    # passed to _fetch_funds_phase as the "every configured account
    # should have produced a margins row" expected set (see
    # _recover_missing_margins_accounts's docstring for why margins
    # specifically needs this boundary-agnostic expected-vs-actual
    # check rather than relying on attrs alone).
    expected_accounts = await _resolve_conn_keys()
    # F9, second half — see `_resolve_inactive_db_accounts()`'s own
    # docstring. Resolved once, up front, alongside `expected_accounts`
    # (both are cheap DB reads, not broker round-trips) so it's
    # available below regardless of which phase(s) actually ran.
    _inactive_db_accounts = await _resolve_inactive_db_accounts()
    # Fire all three broker phases concurrently instead of sequentially —
    # each phase does its own broker round-trip (funds/positions/holdings),
    # and running them one-after-another made compute_firm_nav() pay the
    # SUM of three round-trips on a cold cache, while the frontend's own
    # separate funds/positions/holdings requests fetch in parallel and
    # only pay one each. Operator: "loading firm nav takes more time in
    # performance page. the other grid elements are loaded fast."
    # Safe to parallelize: each phase mutates its own by-account dict
    # (cash_by_acct/unrealised_by_acct/hold_by_acct); accounts_in/errors
    # are shared lists appended to by all three, but asyncio's
    # single-threaded cooperative scheduling makes list.append/
    # _merge_accounts's membership-check-then-append atomic between
    # await points — no true preemption occurs mid-statement.
    #
    # `cash_total` (v5: cash_sod + option_premium) is STILL fetched here —
    # it is no longer summed into `nav`, but it remains the
    # informational, independently-tested signal of broker cash health
    # (`_funds_null_cash_accounts` et al. — see module docstring for why
    # this was chosen over repurposing the field).
    cash_total, unrealised_live, holdings_mtm = await asyncio.gather(
        _fetch_funds_phase(
            accounts_in, errors, cash_by_acct, expected_accounts,
            kite_cash_by_acct,
        ),
        _fetch_positions_phase(
            accounts_in, errors, unrealised_by_acct, today_realised_by_acct,
            positions_mtm_v4_by_acct, kite_positions_mtm_by_acct,
        ),
        _fetch_holdings_phase(accounts_in, errors, _ticker, hold_by_acct),
    )

    # 2026-11-20 fix (F9, final safety net — live incident: ZG0790 was
    # `is_active=False` for most of a day, and NAV silently omitted it
    # entirely with no understated flag at all).
    #
    # `expected_accounts` now includes every DB-known `broker_accounts`
    # row, active or not (see `_resolve_conn_keys()`'s own docstring).
    # The margins/funds phase already reacts to that expansion via
    # `_recover_missing_margins_accounts()` — margins is the ONE leg
    # where "expected but absent" is unambiguous (every account always
    # produces exactly one row on a healthy fetch; see that function's
    # own docstring), so a disabled account with a real funds LKG lands
    # as an informational "degraded — served last-known-good" entry,
    # correctly NOT understated, and is merged into `accounts_in`.
    #
    # This check is the layer ABOVE that: a DB-known account that
    # contributed NOTHING AT ALL — not even a margins LKG substitute
    # (a cold account, or one that was never fetched before being
    # disabled) — would otherwise vanish from `accounts_in` entirely,
    # exactly reproducing the live incident with zero signal. Checking
    # `accounts_in` (not `pos_by_acct`/`hold_by_acct` individually) is
    # deliberate: positions and holdings CAN legitimately be flat/empty
    # for a healthy, active account (same reasoning
    # `_recover_missing_margins_accounts`'s own docstring gives for why
    # ITS check is scoped to margins only), so a per-leg "not in
    # pos_by_acct" test would false-positive on every genuinely flat
    # account. `accounts_in` has no such ambiguity: an account is added
    # to it only when SOME phase actually produced a row for it
    # (healthy fetch OR a real LKG substitute) — an account absent from
    # it contributed literally nothing.
    #
    # This check alone is NOT sufficient once margins has a real LKG for
    # a disabled account (the realistic post-F4 steady state): margins'
    # own recovery merges that account into `accounts_in`, so it no
    # longer reads as "truly absent" here even though its positions/
    # holdings legs are still silently zero. See the dedicated,
    # `is_active`-keyed check immediately below, which closes that case
    # directly instead of relying on `accounts_in` membership.
    if expected_accounts:
        _truly_absent = sorted(set(expected_accounts) - set(accounts_in) - {"TOTAL"})
        _already_flagged = {
            e for e in errors if e.startswith(_UNDERSTATED_TAG)
        }
        for _acct in _truly_absent:
            # Skip when the margins-specific path already produced an
            # UNDERSTATED entry naming this exact account (e.g. margins
            # itself had no LKG either) — both checks would otherwise
            # report the identical fact twice in `note`. A dedicated
            # per-phase entry (margins, positions, etc. naming this
            # account) always wins; this generic entry is the fallback
            # for when NOTHING else already said so.
            if any(_acct in e for e in _already_flagged):
                continue
            errors.append(
                f"{_UNDERSTATED_TAG}account: {_acct} contributed no data "
                f"(cash/positions/holdings) to this NAV computation"
            )

    # F9, second half (advisor-driven correction) — a disabled account's
    # positions/holdings are UNKNOWN, not a confirmed zero, regardless
    # of whether margins happened to find a real LKG for it (which would
    # otherwise mask the gap above by merging the account into
    # `accounts_in`). Keyed directly on the DB's own `is_active` column
    # via `_resolve_inactive_db_accounts()` — see that function's own
    # docstring for why a registry-diff-based check would false-positive
    # during a transient UDS blip, and why margins/positions/holdings
    # genuinely need separate treatment here (margins has an unambiguous
    # per-account presence signal; positions/holdings do not). Fires
    # EVERY cycle an account stays disabled — operator-visible
    # consequence: `write_nav_snapshot()` skips for up to the retry-grace
    # window, then force-writes labeled UNDERSTATED, for as long as that
    # account remains inactive. This is the plan's own explicit ask
    # ("mark the NAV write understated=True when any known account —
    # active or not — has no data contributing to the total"), not an
    # accidental side effect.
    for _acct in sorted(a for a in _inactive_db_accounts if a and a != "TOTAL"):
        errors.append(
            f"{_UNDERSTATED_TAG}account: {_acct} disabled — "
            f"positions/holdings not fetched"
        )

    # v5: cumulative_realized_pnl — runs AFTER the three broker phases
    # (not folded into the asyncio.gather() above), because it depends on
    # `today_realised_by_acct`, which `_fetch_positions_phase` only
    # finishes populating once that gather() completes. This is a local
    # DB query, not a broker round-trip, so the small sequential addition
    # here does not reintroduce the sum-of-three-round-trips perf
    # regression `asyncio.gather()` above exists to avoid (see
    # `TestComputeFirmNavPhasesRunConcurrently` in test_nav_by_account.py).
    realized_by_acct: dict[str, float] = {}
    covered_by_acct: dict[str, bool] = {}
    cumulative_realized_pnl = await _fetch_realized_pnl_phase(
        accounts_in, errors, today_realised_by_acct, realized_by_acct, today=today,
        expected_accounts=expected_accounts, covered_by_account=covered_by_acct,
    )

    # v5: cash_flows_net — always 0.0 today; see _resolve_net_cash_flows's
    # own docstring for the forward-wiring contract. Resolved per account
    # (not a single flat call) so a future real implementation can key on
    # account + as_of_date without a signature change at any call site.
    cash_flows_by_acct: dict[str, float] = {}
    cash_flows_net = 0.0
    for acct in accounts_in:
        if not acct or acct == "TOTAL":
            continue
        cf = await _resolve_net_cash_flows(acct, today)
        cash_flows_by_acct[acct] = cf
        cash_flows_net += cf

    # Per-account `by_account` rows, EACH using its own correctly-chosen
    # formula — Kite real-cash (2026-12-03 fix) vs. the unchanged v4
    # fallback for every other broker — see `_nav_account_row()`'s own
    # docstring. The firm-wide `nav` is the SUM of these rows' own
    # `nav` values — never a separate firm-level formula — so
    # `sum(by_account) == nav` holds by construction across both
    # branches at once.
    by_account: dict[str, dict[str, float]] = {}
    for acct in accounts_in:
        c = cash_by_acct.get(acct, 0.0)
        u = unrealised_by_acct.get(acct, 0.0)
        h = hold_by_acct.get(acct, 0.0)
        r = realized_by_acct.get(acct, 0.0)
        cf = cash_flows_by_acct.get(acct, 0.0)
        v4_pos = positions_mtm_v4_by_acct.get(acct, 0.0)
        covered = covered_by_acct.get(acct, False)
        broker_kind = _resolve_broker_kind_for_account(acct)
        kite_cash = kite_cash_by_acct.get(acct, 0.0)
        kite_pos = kite_positions_mtm_by_acct.get(acct, 0.0)
        by_account[acct] = _nav_account_row(
            acct, c, u, h, r, cf, v4_pos, covered,
            broker_kind, kite_cash, kite_pos,
        )

    nav = sum(row["nav"] for row in by_account.values())

    # `understated` (2026-09-27 council audit follow-up) — the subset of
    # `errors` where a leg genuinely contributed LESS than its real value
    # this cycle (no LKG anywhere to freeze to). `errors` as a whole stays
    # the broader "something was degraded" signal (drives `note` + the
    # public route's masking + auth.py's `stale`); `understated` is the
    # narrower "the NUMBER is actually wrong" signal `write_nav_snapshot`
    # gates its never-poison-a-clean-row check on. An LKG-substituted
    # account (real, if slightly old, values) is intentionally NOT in
    # this list — see `_UNDERSTATED_TAG`'s docstring.
    #
    # 2026-11-30 (operator-approved correction — this is NOT the behaviour
    # of an earlier version of this redesign): an account with NO
    # `broker_pnl_history` coverage at all (today: every Dhan/Groww
    # account) is no longer flagged `_UNDERSTATED_TAG` for that reason —
    # that account's `nav` instead uses the OLD v4 formula in full (cash
    # included), which is a deliberate, equally-valid, currently-
    # permanent per-account formula choice, not a degraded state. A
    # GENUINE realized-P&L gap (a mask collision, the coverage query
    # itself failing this cycle, or a stale-but-covered account missing
    # real trading sessions between its last sync and today) is still
    # flagged — see `_fetch_realized_pnl_phase()`'s own docstring for the
    # exact distinctions.
    understated = [e for e in errors if e.startswith(_UNDERSTATED_TAG)]

    return {
        "nav": round(nav, 2),
        "cash_total": round(cash_total, 2),                      # informational aggregate — see module docstring
        "positions_mtm": round(unrealised_live, 2),               # informational aggregate: unrealised_live only
        "holdings_mtm": round(holdings_mtm, 2),                   # = Σ holding.cur_val
        "cumulative_realized_pnl": round(cumulative_realized_pnl, 2),  # informational aggregate
        "cash_flows_net": round(cash_flows_net, 2),                     # informational aggregate (always 0.0 today)
        "accounts": sorted(accounts_in),
        "errors": errors,
        "understated": understated,
        "by_account": by_account,
    }


async def write_nav_snapshot(
    target_date: Optional[date] = None, force: bool = False,
) -> dict:
    """Compute today's NAV and write it to `nav_daily` (upsert).
    Returns the snapshot dict + the row id.

    Idempotent — same `as_of_date` re-writes the existing row (e.g.
    operator triggers a recompute mid-day after an outage clears).

    Never-poison-persisted-storage guard (mirrors CLAUDE.md's "Staleness
    indicator freeze rule" — the positions/holdings frontend cache
    invariant "any response carrying stale_accounts... is never written
    to Tier 2 [localStorage]... to prevent poisoning the cache with a
    masked-failure value", applied here to `nav_daily`, the persisted
    analog).

    Gates purely on `snap["understated"]` (NOT the broader `errors`):
    an LKG-substituted account's contributed number is correct (if
    slightly old) — that degradation is informational only (still
    recorded in `note`) and must NOT block the write. An understated
    leg (no LKG anywhere — the number is actually wrong, not just old)
    skips the write UNLESS `force=True`, even for the day's first-ever
    snapshot — 2026-09-27 council audit follow-up: the scheduled 23:45
    IST write is usually the day's ONLY write, so a narrower "only skip
    if it would overwrite an already-clean row" guard never engages for
    that case, letting a permanently-understated row land as
    investor-facing history with only an easy-to-miss `note` marking it.
    A MISSING `nav_daily` row for a day is operator-visible (a gap in
    the NAV history chart/table); an understated one silently looks
    like a real, if bad, day.

    `force=True` (2026-09-27 council audit, second-pass refinement):
    the retry window for a skipped write is short and finite —
    `_run_nav_compute_once` (background.py) only retries between the
    scheduled fire time (~23:45 IST) and IST midnight (`now.time() <
    target`'s gate stops firing once `today` rolls over), and there is
    no backfill path (`POST /compute` always targets TODAY's live
    broker state, never a past date). A single account stuck offline
    all evening (documented Dhan margins flakiness — see
    `_MARGINS_SSOT_TTL`'s comment) would otherwise mean this trading
    day NEVER gets a `nav_daily` row at all — permanently, not just
    delayed — which breaks unit pricing (units × nav_per_unit) and the
    8-year SEBI audit history worse than a visibly-marked understated
    row would. `_run_nav_compute_once` passes `force=True` once the
    clock passes `target + _NAV_FORCE_GRACE` (NOT a fixed IST-midnight-
    adjacent time — see that constant's own docstring for why it must
    be relative to `target`) so a degraded-but-present row always beats
    a permanent gap, while every earlier attempt still gets the full
    skip-and-retry protection.

    OPERATOR POLICY DECISION (2026-09-27, confirmed): a forced write
    (`force=True` with `understated` legs) NEVER downgrades an
    already-good row. Before writing, this function checks whether a
    `nav_daily` row already exists for `target` — if one does (e.g. an
    earlier cycle that day computed cleanly, or an interim NSE-close
    snapshot), the forced write is skipped entirely and that existing
    row is left untouched, rather than being overwritten by a later,
    worse (understated) number from an account that broke afterward.
    Forcing only ever fills a genuine GAP (no row for `target` yet), it
    never regresses one. An account that stays broken with no
    last-known-good available (e.g. an expired credential), on a day
    with no earlier clean row, still gets a FORCED, clearly-labelled
    (`note` contains "UNDERSTATED" / "FORCED") understated row rather
    than the day having none at all — that residual case is accepted
    as strictly better than a permanent gap. `_NAV_FORCE_GRACE`
    (background.py) is a module constant the operator may want tuned
    (or exposed via `/admin/settings`) depending on how much protection
    window vs. guaranteed-daily-row they prefer.

    Returns `snap` with `snap["skipped_write"] = True` added when the
    write was skipped (only possible when NOT forced) —
    `_run_nav_compute_once` checks this to pop its once-per-day latch
    so the next 30s poll retries instead of considering the day done.
    """
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from backend.api.database import async_session
    from backend.api.models import NavDaily
    from backend.shared.helpers.date_time_utils import timestamp_indian

    snap = await compute_firm_nav()
    target = target_date or timestamp_indian().date()

    note = None
    if snap["errors"]:
        note = "errors: " + " | ".join(snap["errors"])[:500]

    if snap.get("understated") and not force:
        logger.warning(
            f"nav_daily: SKIPPED write for {target.isoformat()} — understated "
            f"legs (no last-known-good available): "
            f"{' | '.join(snap['understated'])[:400]}"
        )
        return {**snap, "skipped_write": True}

    if snap.get("understated") and force:
        from sqlalchemy import select

        async with async_session() as _chk:
            _existing_id = await _chk.scalar(
                select(NavDaily.id).where(NavDaily.as_of_date == target)
            )
        if _existing_id is not None:
            # A row for today already exists (an earlier clean cycle, or an
            # interim snapshot) — never downgrade it with a later, worse
            # understated number. Forcing only ever fills a genuine gap.
            logger.warning(
                f"nav_daily: SKIPPED forced write for {target.isoformat()} — "
                f"a row already exists for today; never downgrade an "
                f"existing good/interim snapshot with an understated one: "
                f"{' | '.join(snap['understated'])[:400]}"
            )
            return {**snap, "skipped_write": True}
        logger.warning(
            f"nav_daily: FORCED write for {target.isoformat()} after the "
            f"retry grace period despite understated legs — no row exists "
            f"for today yet, so a degraded row beats a permanent gap: "
            f"{' | '.join(snap['understated'])[:400]}"
        )
        note = (note or "") + " [FORCED after retry grace — value UNDERSTATED]"

    async with async_session() as s:
        stmt = pg_insert(NavDaily).values(
            as_of_date=target,
            nav=snap["nav"],
            cash_total=snap["cash_total"],
            positions_mtm=snap["positions_mtm"],
            holdings_mtm=snap["holdings_mtm"],
            accounts_snapshot=snap["accounts"],
            note=note,
        ).on_conflict_do_update(
            index_elements=["as_of_date"],
            set_=dict(
                nav=snap["nav"],
                cash_total=snap["cash_total"],
                positions_mtm=snap["positions_mtm"],
                holdings_mtm=snap["holdings_mtm"],
                accounts_snapshot=snap["accounts"],
                note=note,
            ),
        )
        await s.execute(stmt)
        await s.commit()
    logger.info(
        f"nav_daily: wrote NAV ₹{snap['nav']:,.0f} for {target.isoformat()} "
        f"(cash ₹{snap['cash_total']:,.0f} + pos ₹{snap['positions_mtm']:,.0f} "
        f"+ hold ₹{snap['holdings_mtm']:,.0f}, accts={len(snap['accounts'])}, "
        f"errors={len(snap['errors'])})"
    )
    return snap
