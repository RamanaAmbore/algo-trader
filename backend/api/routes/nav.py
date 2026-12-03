"""
NAV — firm-level daily NAV time series + ad-hoc recompute.

Read endpoints:
    GET /api/nav/                 — list NAV history (paginated by days)
    GET /api/nav/latest           — most recent NAV row + diff vs prior day

Write endpoints:
    POST /api/nav/compute         — operator-triggered recompute (admin / ops)
    POST /api/nav/{date}/note     — operator note on a historical row

All gated by the slice-7j caps `view_nav` (broad — admin / trader /
risk / ops / observer / demo) and `trigger_nav_compute` (admin / ops).
Demo can read but not trigger; trader / risk / observer are read-only.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional

import msgspec
from litestar import Controller, get, post
from litestar.exceptions import HTTPException
from sqlalchemy import select, desc

from backend.api.database import async_session
from backend.api.models import NavDaily, User
from backend.api.rbac import cap_guard
from backend.api.auth_guard import jwt_guard
from litestar import Request


class NavRow(msgspec.Struct):
    as_of_date:        str
    nav:               float
    cash_total:        float
    positions_mtm:     float
    holdings_mtm:      float
    accounts_snapshot: list[str]
    note:              Optional[str]


class NavListResponse(msgspec.Struct):
    rows: list[NavRow]
    days: int


class NavLatestResponse(msgspec.Struct):
    latest:    Optional[NavRow]
    prior:     Optional[NavRow]
    day_delta: Optional[float]      # latest.nav - prior.nav (₹)
    day_delta_pct: Optional[float]  # day_delta / prior.nav


class NavComputeResponse(msgspec.Struct):
    as_of_date:    str
    nav:           float
    cash_total:    float
    positions_mtm: float
    holdings_mtm:  float
    accounts:      list[str]
    errors:        list[str]
    # 2026-09-27 council audit: write_nav_snapshot() can now SKIP the
    # actual nav_daily upsert (an understated leg — no last-known-good
    # anywhere) while still returning the computed-but-unpersisted
    # figures above. Pre-fix this endpoint always returned a normal 200
    # with numbers, silently implying a row was written even when it
    # wasn't. `written=False` makes that distinguishable — the operator
    # explicitly triggered this as a "compute now" action and must know
    # whether it actually landed in nav_daily.
    written:       bool = True


class NavByAccountRow(msgspec.Struct):
    """One account's live per-account NAV breakdown — SSOT row shape
    shared by PerformancePage's NAV grid, NavCard's FIRM NAV panel, and
    the dashboard NAV chip (all ultimately sum/read these same rows).

    2026-12-03 Kite real-cash NAV fix (see backend/api/algo/nav.py's
    module docstring's "Kite real-cash NAV fix" section for the full
    defect writeup and live before/after numbers; SUPERSEDES the
    2026-11-30 description below for what `"v5"` actually computes —
    the STRING is unchanged, only its meaning is): `nav` is driven by
    ONE of two DIFFERENT formulas per account, selected by `nav_formula`
    — now keyed on broker IDENTITY, never on `broker_pnl_history`
    coverage:
      - `"v5"` (Kite): `nav = holdings_mtm + nav_positions + nav_cash`,
        where `nav_cash` = `opening_balance − option_premium`
        (sign-flipped vs. the informational `cash` field below) and
        `nav_positions` classifies each row — an option contributes
        `quantity × last_price` (market value, any quantity including
        a same-day-closed one), everything else contributes `pnl`
        (ungated) or today-only M2M for an overnight-carried future.
        `cash`/`pos_m2m`/`cumulative_realized_pnl` are PURELY
        INFORMATIONAL for this row — none of them feed `nav`.
      - `"v4_fallback"` (non-Kite — today: every Dhan/Groww account):
        the OLD v4 formula, verbatim, UNCHANGED —
        `nav = cash + (unrealised[qty!=0] + realised, UNGATED) + holdings_mtm`.
        Here `cash` genuinely IS a `nav` ingredient, and `nav_cash`/
        `nav_positions` below equal `cash`/`pos_m2m`'s ungated sibling
        respectively.

    `nav == nav_cash + nav_positions + holdings_mtm` is a UNIVERSAL
    identity across BOTH branches (unlike the pre-2026-12-03
    `cash`/`pos_m2m`/`cumulative_realized_pnl`-based reconciliation,
    which held only approximately for a "v4_fallback" row with a
    partial exit this session, and not at all for a "v5" row once
    `nav_cash` stopped being `cash` itself).
    """
    account:      str
    cash:         float   # cash_sod + option_premium — ALWAYS informational
                           # (never feeds nav directly — see nav_cash below,
                           # which is the real nav ingredient for BOTH branches).
    pos_m2m:      float   # Σ position.unrealised(qty!=0) ONLY — informational,
                           # see nav_positions below for the real nav ingredient.
    holdings_mtm: float   # Σ holdings.cur_val
    nav:          float   # THIS account's own formula — see nav_formula below.
    # Additive (2026-11-30, NAV v5 per-account correction) — always
    # populated for every real account row; PURELY INFORMATIONAL post-
    # 2026-12-03 for every account (never feeds `nav`, Kite included).
    cumulative_realized_pnl: float = 0.0
    # "v5" or "v4_fallback" — which formula produced THIS row's `nav`.
    # See `_nav_account_row()` in backend/api/algo/nav.py. Empty string
    # only for a row this route built with no matching `by_account`
    # entry (should not occur in practice).
    nav_formula:  str = ""
    # Additive (2026-12-03 Kite real-cash NAV fix) — the EXACT two
    # terms THIS row's own `nav` was built from (plus `holdings_mtm`),
    # broker-agnostic: `nav == nav_cash + nav_positions + holdings_mtm`
    # ALWAYS holds, for both "v5" and "v4_fallback" rows. See
    # `_nav_account_row()`'s own docstring in backend/api/algo/nav.py.
    nav_cash:      float = 0.0
    nav_positions: float = 0.0


class NavByAccountResponse(msgspec.Struct):
    rows:   list[NavByAccountRow]
    total:  Optional[NavByAccountRow]
    as_of:  str
    errors: list[str]


class InvestorSlice(msgspec.Struct):
    """Per-investor NAV slice. Returned by /api/nav/me.

    Calculation: units model (compute_slice in investor_units.py).
        units_held(user, t)   = Σ units_delta for events ≤ t
        total_units(t)        = Σ units_held across every LP
        nav_per_unit(t)       = firm_nav(t) / total_units(t)
        nav_share             = units_held × nav_per_unit
        cost_basis            = Σ amount (subscription+bootstrap)
                                − Σ amount (redemption)
        pnl                   = nav_share − cost_basis
        pnl_pct               = pnl / cost_basis (when basis > 0)
        day_delta_share       = nav_share(today) − nav_share(prior),
                                computed off the same event set so
                                subscriptions/redemptions between the
                                two snapshots show as capital
                                movements, not P&L.

    Auto-bootstrap (ensure_all_bootstrapped) backfills missing
    eligible LPs into the events register on first read, encoding
    their v1 share_pct + contribution. When share_pcts sum to 100,
    bootstrap reproduces v1 numbers exactly; otherwise units
    proportionally redistribute and slices sum to firm_nav by
    construction.

    `share_pct` + `contribution` are kept in the response shape for
    LP-facing display + back-compat with NavCard.svelte — the math
    no longer reads them.
    """
    username:              str
    share_pct:             float        # 0..100 (display only)
    contribution:          float        # ₹ initial / cumulative (display only)
    firm_nav:              float        # latest NavDaily.nav
    nav_share:             float        # units_held × nav_per_unit
    pnl:                   float        # nav_share - cost_basis
    pnl_pct:               Optional[float]
    day_delta_share:       Optional[float]
    day_delta_share_pct:   Optional[float]
    as_of_date:            Optional[str]


class InvestorHistoryPoint(msgspec.Struct):
    """One day of the per-investor NAV curve."""
    as_of_date: str
    firm_nav:   float
    nav_share:  float
    pnl:        float


class InvestorHistoryResponse(msgspec.Struct):
    rows:      list[InvestorHistoryPoint]
    days:      int
    share_pct: float
    contribution: float


async def _resolve_live_firm_nav(rows: list) -> float:
    """Compute live intraday firm NAV; fall back to the latest EOD snapshot
    on broker outage so the investor slice never returns zero."""
    try:
        from backend.api.algo.nav import compute_firm_nav
        snap = await compute_firm_nav()
        return float(snap.get("nav") or 0.0)
    except Exception:
        return float(rows[0].nav) if rows else 0.0


async def _compute_day_delta_share(
    rows: list,
    user,
    all_events: list,
    slice_now: dict,
) -> tuple[Optional[float], Optional[float]]:
    """Compute the per-investor day-delta and day-delta-pct using the prior
    NAV snapshot.  Returns (day_delta_share, day_delta_share_pct) — both
    None when there is no prior snapshot row."""
    from backend.api.algo.investor_units import slice_value
    if len(rows) < 2:
        return None, None
    user_events = [e for e in all_events if e.user_id == user.id]
    prior_val, _ = slice_value(
        user_events, all_events, float(rows[1].nav),
        as_of=rows[1].as_of_date,
    )
    day_delta_share = slice_now["nav_share"] - prior_val
    day_delta_share_pct = (day_delta_share / prior_val) if prior_val else None
    return day_delta_share, day_delta_share_pct


def _to_row(r: NavDaily) -> NavRow:
    return NavRow(
        as_of_date=r.as_of_date.isoformat() if r.as_of_date else "",
        nav=float(r.nav or 0.0),
        cash_total=float(r.cash_total or 0.0),
        positions_mtm=float(r.positions_mtm or 0.0),
        holdings_mtm=float(r.holdings_mtm or 0.0),
        accounts_snapshot=list(r.accounts_snapshot or []),
        note=r.note,
    )


def _nav_caller_role_from_header(request: Request) -> Optional[str]:
    """Decode the raw Authorization header's JWT role claim directly —
    deliberately NOT via `rbac.resolve_role_from_connection`.

    `nav_by_account` carries no guard, so no guard ever populates
    `connection.state.token_payload` for this specific route. Every
    caller — including `designated`/`admin` — therefore resolves
    through `resolve_role_from_connection`'s `{}` → `normalise_role(None)`
    fallback to `"partner"`, regardless of who's actually calling. Using
    that resolver for a partner-only check here would misclassify every
    other role as partner too and blank the grid for everyone. This
    helper mirrors `auth_guard.is_admin_request`'s own pattern (decode
    the header independent of any guard state) instead, returning the
    RAW claimed role (or None) with no `normalise_role` fallback — a
    missing/invalid/absent header must read as "unknown", never as
    "partner" by default, or this check would re-create the exact trap
    it exists to avoid.
    """
    try:
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return None
        token = auth_header.removeprefix("Bearer ").strip()
        from backend.api.routes.auth import verify_token
        payload = verify_token(token)
        if not payload:
            return None
        role = payload.get("role")
        return str(role).strip().lower() if role else None
    except Exception:
        return None


async def _nav_scoped_accounts(request: Request, by_acct: dict) -> dict:
    """Narrow `by_acct` to the caller's own accounts when they're a
    `trader` (horizontally scoped to `user_scope_for_connection`'s
    `assigned_accounts`); every other role passes `by_acct` through
    unchanged. Extracted from `nav_by_account()` — see that route's own
    docstring for the trader-scoping rationale shared with
    /api/positions, /api/holdings, /api/funds."""
    from backend.api.rbac import (
        normalise_role, resolve_role_from_connection, user_scope_for_connection,
    )
    role = normalise_role(resolve_role_from_connection(request))
    if role != "trader":
        return by_acct
    allowed, _ = await user_scope_for_connection(request)
    allowed_set = {str(a).upper() for a in (allowed or [])}
    return {a: v for a, v in by_acct.items() if str(a).upper() in allowed_set}


def _nav_build_account_rows(by_acct: dict, admin: bool) -> list["NavByAccountRow"]:
    """Build one `NavByAccountRow` per account (sorted by account code),
    masking the account code for non-admin callers.

    2026-11-30 — a row's own `nav_formula`/`cumulative_realized_pnl` are
    always populated here even though `compute_firm_nav()` always
    carries both (see `_nav_account_row()` in backend/api/algo/nav.py):
    a row's own `nav_formula` is the operator's ONLY way to tell which
    of the two different formulas produced that row's `nav`.
    """
    from backend.shared.helpers.utils import mask_account
    rows: list[NavByAccountRow] = []
    for acct in sorted(by_acct.keys()):
        v = by_acct[acct]
        code = acct if admin else mask_account(acct)
        rows.append(NavByAccountRow(
            account=code,
            cash=float(v.get("cash", 0.0)),
            pos_m2m=float(v.get("pos_m2m", 0.0)),
            holdings_mtm=float(v.get("holdings_mtm", 0.0)),
            nav=float(v.get("nav", 0.0)),
            cumulative_realized_pnl=float(v.get("cumulative_realized_pnl", 0.0)),
            nav_formula=str(v.get("nav_formula", "")),
            nav_cash=float(v.get("nav_cash", 0.0)),
            nav_positions=float(v.get("nav_positions", 0.0)),
        ))
    return rows


def _nav_total_formula(rows: list["NavByAccountRow"]) -> str:
    """Resolve the TOTAL row's `nav_formula` label.

    TOTAL has no single formula of its own — it sums rows that may
    individually be "v5" or "v4_fallback". Surface the single formula
    verbatim when every row agrees (the common case today: a firm with
    only Kite accounts, or only Dhan/Groww accounts); otherwise "mixed"
    so the operator never reads a TOTAL row as if one formula drove the
    whole number.
    """
    formulas = {r.nav_formula for r in rows if r.nav_formula}
    if len(formulas) == 1:
        return formulas.pop()
    return "mixed" if formulas else ""


def _nav_build_total_row(rows: list["NavByAccountRow"]) -> Optional["NavByAccountRow"]:
    """Sum per-account rows into the TOTAL row, or None when there are
    no rows at all."""
    if not rows:
        return None
    return NavByAccountRow(
        account="TOTAL",
        cash=round(sum(r.cash for r in rows), 2),
        pos_m2m=round(sum(r.pos_m2m for r in rows), 2),
        holdings_mtm=round(sum(r.holdings_mtm for r in rows), 2),
        nav=round(sum(r.nav for r in rows), 2),
        cumulative_realized_pnl=round(sum(r.cumulative_realized_pnl for r in rows), 2),
        nav_formula=_nav_total_formula(rows),
        nav_cash=round(sum(r.nav_cash for r in rows), 2),
        nav_positions=round(sum(r.nav_positions for r in rows), 2),
    )


def _nav_mask_errors(raw_errors: list[str], admin: bool) -> list[str]:
    """Mask account codes in error strings for non-admin callers.

    2026-09-27 council audit follow-up: `errors` now routinely carries
    raw account codes (e.g. "margins: DH6847 fetch failed ...") since
    the degraded-fetch freeze fix populates it — mask them for
    non-admin callers exactly like every account code in `rows`, on
    this SAME unauthenticated/unguarded route.
    """
    if admin:
        return raw_errors
    from backend.shared.helpers.utils import mask_account_in_text
    return [mask_account_in_text(e) for e in raw_errors]


async def _load_user_history_data(username: str, cutoff) -> tuple:
    """Fetch user row, investor events, and NavDaily rows for the history endpoint.

    Returns (user, share_pct, contribution, user_events, nav_rows).
    Raises HTTPException(401/404) when the user cannot be resolved.
    """
    from backend.api.algo.investor_units import (
        compute_slice_history, ensure_all_bootstrapped, fetch_all_events,
    )
    from backend.api.models import NavDaily, User
    from sqlalchemy import select
    async with async_session() as s:
        user = (await s.execute(
            select(User).where(User.username == username)
        )).scalar_one_or_none()
        if user is None:
            raise HTTPException(status_code=404, detail="User not found")
        await ensure_all_bootstrapped(s)
        all_events = await fetch_all_events(s)
        user_events = [e for e in all_events if e.user_id == user.id]
        nav_rows = (await s.execute(
            select(NavDaily)
              .where(NavDaily.as_of_date >= cutoff)
              .order_by(NavDaily.as_of_date.asc())
        )).scalars().all()
    share_pct     = float(user.share_pct or 0.0)
    contribution  = float(user.contribution or 0.0)
    history       = compute_slice_history(user_events, all_events, nav_rows)
    return share_pct, contribution, history


class NavController(Controller):
    path = "/api/nav"

    @get("/", guards=[cap_guard("view_nav")])
    async def list_nav(self, request: Request, days: int = 90) -> NavListResponse:
        """NAV history — last `days` rows (default 90, cap 1825 ≈ 5y).
        Sorted ASC by date (oldest first) so the chart plots left-to-right.

        2026-10-31 security fix: `partner` must not see the firm-wide NAV
        time series here — their correctly-scoped view is `/api/nav/me`
        / `/me/history`. Unlike `nav_by_account` just below, THIS route
        carries `guards=[cap_guard("view_nav")]`, and `view_nav` is
        demo-eligible, so `cap_guard` already ran `auth_or_demo_guard`
        before this handler — `connection.state.token_payload` is
        reliably fresh from the DB by the time we get here. So this
        check uses `resolve_role_from_connection` directly, NOT the
        header-decode helper `nav_by_account` needs — the two routes
        resolve role differently on purpose; do not "simplify" them to
        share one mechanism without first fixing `nav_by_account`'s
        missing guard (a larger, out-of-scope change — see that route's
        own docstring).
        """
        from backend.api.rbac import normalise_role, resolve_role_from_connection
        if normalise_role(resolve_role_from_connection(request)) == "partner":
            return NavListResponse(rows=[], days=max(1, min(int(days or 90), 1825)))

        days = max(1, min(int(days or 90), 1825))
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).date()
        async with async_session() as s:
            rows = (await s.execute(
                select(NavDaily)
                  .where(NavDaily.as_of_date >= cutoff)
                  .order_by(NavDaily.as_of_date.asc())
            )).scalars().all()
        return NavListResponse(rows=[_to_row(r) for r in rows], days=days)

    @get("/by-account")
    async def nav_by_account(self, request: Request) -> NavByAccountResponse:
        """Per-account LIVE NAV breakdown — the SAME per-account computation
        `compute_firm_nav()` uses for the firm total
        (`backend/api/algo/nav.py`), broken out per account. Each row
        carries its own `nav_formula` ("v5" or "v4_fallback") since
        2026-11-30 — NOT one formula firm-wide; see
        `NavByAccountRow`'s own docstring. This is the
        SSOT for PerformancePage's NAV grid; it replaces the parallel
        client-side formula that used to live in
        `frontend/src/lib/data/nav.js` (`navRowForAccount`/`navByAccount`,
        removed 2026-09) — that formula had drifted (missing `realised`,
        no unrealised qty!=0 gate, no holdings ticker-rescue fallback).

        Deliberately unguarded — this route follows the SAME public/masked
        pattern `/api/funds`, `/api/positions`, `/api/holdings` already use
        (see `backend/api/routes/funds.py:get_funds`): real live numbers
        for every visitor (anonymous /performance investors included, same
        as NavCard's public firm-aggregate panel), account codes masked
        for non-admin/non-designated callers via `mask_account`, and
        `trader` role horizontally scoped to `assigned_accounts`. This
        does NOT expose anything the three underlying routes don't already
        expose individually — it's an aggregate view over the same data.

        2026-10-31 security fix: a `partner` (LP) caller must not see the
        firm-wide per-account breakdown here — partner's own correctly-
        scoped view is `GET /api/nav/me` / `/me/history` (the units-based
        `InvestorSlice`). Checked via `_nav_caller_role_from_header`, NOT
        `resolve_role_from_connection` (see that helper's own docstring —
        this route's missing guard means the latter misclassifies every
        caller as partner). An empty breakdown (no rows, no total) is
        returned rather than a 403, mirroring the existing `trader`-with-
        no-assigned-accounts convention in `_nav_scoped_accounts()` and
        avoiding a 403 toast on a route the frontend polls.
        """
        from backend.api.algo.nav import compute_firm_nav as _algo_compute_firm_nav
        from backend.api.auth_guard import is_admin_request

        if _nav_caller_role_from_header(request) == "partner":
            return NavByAccountResponse(
                rows=[], total=None,
                as_of=datetime.now(timezone.utc).isoformat(), errors=[],
            )

        snap = await _algo_compute_firm_nav()
        by_acct: dict = dict(snap.get("by_account") or {})
        by_acct = await _nav_scoped_accounts(request, by_acct)

        admin = is_admin_request(request)
        rows = _nav_build_account_rows(by_acct, admin)
        total = _nav_build_total_row(rows)

        raw_errors = list(snap.get("errors") or [])
        errors = _nav_mask_errors(raw_errors, admin)

        return NavByAccountResponse(
            rows=rows,
            total=total,
            as_of=datetime.now(timezone.utc).isoformat(),
            errors=errors,
        )

    @get("/latest", guards=[cap_guard("view_nav")])
    async def latest_nav(self) -> NavLatestResponse:
        """Most recent NAV row + delta vs the prior day. Used by the
        page-header NAV chip on /nav and the dashboard summary card."""
        async with async_session() as s:
            rows = (await s.execute(
                select(NavDaily)
                  .order_by(desc(NavDaily.as_of_date))
                  .limit(2)
            )).scalars().all()
        latest = _to_row(rows[0]) if len(rows) >= 1 else None
        prior  = _to_row(rows[1]) if len(rows) >= 2 else None
        delta: Optional[float] = None
        delta_pct: Optional[float] = None
        if latest is not None and prior is not None:
            delta = latest.nav - prior.nav
            delta_pct = (delta / prior.nav) if prior.nav else None
        return NavLatestResponse(
            latest=latest, prior=prior,
            day_delta=delta, day_delta_pct=delta_pct,
        )

    @get("/me", guards=[jwt_guard])
    async def my_slice(self, request: Request) -> InvestorSlice:
        """Per-investor NAV slice for the authenticated user. Uses
        the units-based fund-accounting model: each LP's slice =
        units_held × nav_per_unit, cost basis = Σ subscriptions −
        Σ redemptions. Auto-bootstraps a synthetic event from
        User.share_pct + User.contribution on first compute so the
        first request after deploy returns the same numbers as v1.

        Demo / anonymous → 401 via jwt_guard."""
        from backend.api.algo.investor_units import (
            compute_slice, ensure_all_bootstrapped, fetch_all_events,
        )
        payload = getattr(request.state, "token_payload", {}) or {}
        username = str(payload.get("sub") or "")
        if not username:
            raise HTTPException(status_code=401, detail="No active session")
        async with async_session() as s:
            user = (await s.execute(
                select(User).where(User.username == username)
            )).scalar_one_or_none()
            if user is None:
                raise HTTPException(status_code=404, detail="User not found")
            rows = (await s.execute(
                select(NavDaily)
                  .order_by(desc(NavDaily.as_of_date))
                  .limit(2)
            )).scalars().all()
            firm_nav = await _resolve_live_firm_nav(rows)
            # Fetch events ONCE; compute_slice reuses, day-delta math reuses.
            await ensure_all_bootstrapped(s)
            all_events = await fetch_all_events(s)
            slice_now = await compute_slice(s, user, firm_nav, all_events=all_events)
            day_delta_share, day_delta_share_pct = await _compute_day_delta_share(
                rows, user, all_events, slice_now
            )

        as_of = rows[0].as_of_date.isoformat() if rows else None
        return InvestorSlice(
            username=username,
            share_pct=float(user.share_pct or 0.0),
            contribution=float(user.contribution or 0.0),
            firm_nav=firm_nav,
            nav_share=slice_now["nav_share"],
            pnl=slice_now["pnl"],
            pnl_pct=slice_now["pnl_pct"],
            day_delta_share=(round(day_delta_share, 2)
                             if day_delta_share is not None else None),
            day_delta_share_pct=day_delta_share_pct,
            as_of_date=as_of,
        )

    @get("/me/history", guards=[jwt_guard])
    async def my_history(self, request: Request,
                         days: int = 90) -> InvestorHistoryResponse:
        """Per-investor NAV curve. Walks the firm NavDaily curve and
        computes the LP's slice + cost basis + P&L at each date via
        the units model. Capital movements (subscriptions /
        redemptions) inside the window show up as step changes in
        the slice / cost basis."""
        days = max(1, min(int(days or 90), 1825))
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).date()
        payload = getattr(request.state, "token_payload", {}) or {}
        username = str(payload.get("sub") or "")
        if not username:
            raise HTTPException(status_code=401, detail="No active session")
        share_pct, contribution, history = await _load_user_history_data(username, cutoff)
        out: list[InvestorHistoryPoint] = [
            InvestorHistoryPoint(
                as_of_date=h["as_of_date"],
                firm_nav=h["firm_nav"],
                nav_share=h["nav_share"],
                pnl=h["pnl"],
            )
            for h in history
        ]
        return InvestorHistoryResponse(
            rows=out, days=days,
            share_pct=share_pct, contribution=contribution,
        )

    @post("/compute", guards=[cap_guard("trigger_nav_compute")])
    async def compute_now(self) -> NavComputeResponse:
        """Operator-triggered NAV recompute. Re-aggregates funds +
        positions + holdings for today's IST date and upserts into
        `nav_daily`. Same code path the daily background task
        (`_run_nav_compute_once`, fires at MCX's close-settled moment,
        ≈23:45 IST) uses; idempotent so repeated triggers within the
        day just overwrite the row.

        Use cases:
        - Mid-day check after a position close
        - Backfill after a broker outage
        - Operator wants to see current NAV before EOD

        `written=False` in the response (2026-09-27 council audit) means
        `write_nav_snapshot()` computed these figures but deliberately
        did NOT persist them to `nav_daily` — at least one leg is
        genuinely understated (no last-known-good available anywhere;
        see `snap['errors']`), and writing an understated number would
        be worse than not writing at all. The figures above are still
        the live computed values for the operator's own inspection —
        they are just not (yet) in `nav_daily`. Retrying later (after
        the underlying broker issue clears) will write normally; this
        endpoint does not force a write the way the scheduled
        `_run_nav_compute_once`'s last-ditch-before-midnight call does.
        """
        from backend.api.algo.nav import write_nav_snapshot
        from backend.shared.helpers.date_time_utils import timestamp_indian
        snap = await write_nav_snapshot()
        today = timestamp_indian().date().isoformat()
        return NavComputeResponse(
            as_of_date=today,
            nav=float(snap["nav"]),
            cash_total=float(snap["cash_total"]),
            positions_mtm=float(snap["positions_mtm"]),
            holdings_mtm=float(snap["holdings_mtm"]),
            accounts=snap["accounts"],
            errors=snap["errors"],
            written=not snap.get("skipped_write", False),
        )
