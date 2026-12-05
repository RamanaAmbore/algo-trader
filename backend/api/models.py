"""
SQLAlchemy ORM models — user and partner management.
"""

import secrets as _secrets
from datetime import date, datetime, time, timezone
from typing import Optional

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Text, Time, UniqueConstraint, text
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column


def _gen_account_id() -> str:
    """Generate a unique account key like rambo-a3f8b2."""
    return f"rambo-{_secrets.token_hex(3)}"

from backend.api.database import Base


class User(Base):
    __tablename__ = "users"

    # ── Identity ──────────────────────────────────────────────────────────────
    id: Mapped[int]             = mapped_column(primary_key=True, autoincrement=True)
    account_id: Mapped[str]     = mapped_column(String(16), unique=True, nullable=False, default=_gen_account_id, index=True)
    username: Mapped[str]       = mapped_column(String(64), unique=True, nullable=False, index=True)
    password_hash: Mapped[str]  = mapped_column(Text, nullable=False)
    # Role tiers — single source of truth for privilege. Canonical 5:
    # designated / trader / risk / admin / partner (+ demo synthetic).
    # 'designated' = firm owner; 'admin' = operational support;
    # 'partner' = LP read-only (default for self-registration).
    # See backend/api/rbac.py for the cap matrix.
    role: Mapped[str]           = mapped_column(String(32), nullable=False, default="partner")
    display_name: Mapped[str]   = mapped_column(String(128), nullable=False, default="")
    email: Mapped[Optional[str]]       = mapped_column(String(128), nullable=True)
    phone: Mapped[Optional[str]]       = mapped_column(String(20), nullable=True)

    # ── KYC / compliance ──────────────────────────────────────────────────────
    pan: Mapped[Optional[str]]         = mapped_column(String(10), nullable=True)   # Indian PAN
    aadhaar_last4: Mapped[Optional[str]] = mapped_column(String(4), nullable=True)  # last 4 digits only
    date_of_birth: Mapped[Optional[datetime]] = mapped_column(Date, nullable=True)
    kyc_verified: Mapped[bool]  = mapped_column(Boolean, nullable=False, default=False)

    # ── Address ───────────────────────────────────────────────────────────────
    address_line1: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    address_line2: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    city: Mapped[Optional[str]]          = mapped_column(String(64), nullable=True)
    state: Mapped[Optional[str]]         = mapped_column(String(64), nullable=True)
    pincode: Mapped[Optional[str]]       = mapped_column(String(10), nullable=True)

    # ── Investment / partnership ───────────────────────────────────────────────
    contribution: Mapped[float] = mapped_column(Numeric(16, 4), nullable=False, default=0.0)
    contribution_date: Mapped[Optional[datetime]] = mapped_column(Date, nullable=True)
    share_pct: Mapped[float]    = mapped_column(Numeric(8, 4), nullable=False, default=0.0)

    # ── Bank details (for payouts) ────────────────────────────────────────────
    bank_name: Mapped[Optional[str]]     = mapped_column(String(128), nullable=True)
    bank_account: Mapped[Optional[str]]  = mapped_column(String(32), nullable=True)
    bank_ifsc: Mapped[Optional[str]]     = mapped_column(String(16), nullable=True)

    # ── Nominee ───────────────────────────────────────────────────────────────
    nominee_name: Mapped[Optional[str]]     = mapped_column(String(128), nullable=True)
    nominee_relation: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    nominee_phone: Mapped[Optional[str]]    = mapped_column(String(20), nullable=True)

    # ── Status ────────────────────────────────────────────────────────────────
    is_approved: Mapped[bool]   = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool]     = mapped_column(Boolean, nullable=False, default=True)
    # Per-admin opt-in for getting platform alerts (loss thresholds,
    # market summaries, agent fires, deploy notifications).
    #   - designated rows always receive alerts (this flag is ignored
    #     for them; designated email is broadcast on every event).
    #   - admin rows receive alerts only when this is True.
    #   - partner rows never receive alerts.
    receive_alerts: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Set when an admin/designated resets the user's password via the
    # /admin/users/{u}/reset-password endpoint. The user is forced to
    # set their own password on next login (admin-supplied passwords
    # are throwaway). Cleared by /api/auth/change-password.
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Email verification — required before admin can flip is_approved=True
    # for self-registered users. Populated when /api/auth/verify-email
    # consumes a one-time token.
    email_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # token_version — every JWT carries the value at issue time; admin_guard
    # re-checks DB vs token. Bumping this column invalidates every live JWT
    # for the user. Used by the Suspend / Terminate / Reset Password actions
    # so a force-logout takes effect on the next request.
    token_version: Mapped[int]  = mapped_column(Integer, nullable=False, default=1)
    # Suspension — reversible. Set when admin clicks Suspend; cleared on
    # Reinstate. While suspended, login is blocked AND existing JWTs are
    # invalidated via the token_version bump on the same write.
    suspended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Termination — terminal state, not reversible from the UI. Sets
    # is_active=False and records the wall-clock time. Distinct from a
    # rejected (never-approved) row so the operator can audit the difference.
    terminated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    join_date: Mapped[Optional[datetime]] = mapped_column(Date, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # admin notes

    # ── RBAC scoping (slice 5) ────────────────────────────────────────────────
    # Per-user horizontal scope. Sits ON TOP of the capability matrix:
    # the cap decides "can role X do action Y?", these decide "on which
    # accounts / strategies?". Empty list means "no explicit scope" —
    # designated / risk / admin / partner / demo treat empty as ALL
    # (those roles are firm-wide by design); trader treats empty as
    # NONE (fail-safe — a freshly-assigned trader sees nothing until
    # designated grants accounts explicitly).
    #
    # Stored as JSONB rather than ARRAY for two reasons:
    #   1) avoids an Alembic-style migration in a non-Alembic codebase
    #      (the rest of this app uses JSONB exclusively for list-shaped
    #      data; matches existing convention).
    #   2) trivially extends to richer per-account metadata later
    #      (limits, can_trade_options, etc.) without another column.
    assigned_accounts: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]",
    )
    assigned_strategies: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]",
    )
    # SEBI Cat-III compliance flag. Orthogonal to `role` — the legal
    # designation of compliance officer is a real-world title that can
    # overlap with any role (often risk or admin, sometimes designated). The
    # flag surfaces in the audit UI + future operator-attestation forms
    # without complicating the role enum. NULL = not designated.
    compliance_designated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false",
    )

    # ── Timestamps ────────────────────────────────────────────────────────────
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Impersonation — admin / designated views the platform as a partner
# ---------------------------------------------------------------------------

class ImpersonationEvent(Base):
    """
    Audit row for every impersonation start + end. An actor (admin or
    designated) starts impersonating a target via POST /api/auth/
    impersonate/{target_username}; the row is created at start with
    `ended_at = NULL`. POST /api/auth/stop-impersonate (or token
    expiry, currently 30 min TTL) fills `ended_at` + `end_reason`.

    Write endpoints triggered under an impersonation JWT emit
    WARNING-level logs with `imp_by` so the forensic trail outside this
    table is complete (writes themselves persist via their normal
    audit rows — orders, agent events, settings — but the imp_by
    annotation links them back to the impersonator).
    """
    __tablename__ = "impersonation_events"

    id:                Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    actor_username:    Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor_role_at_time: Mapped[str] = mapped_column(String(32), nullable=False)
    target_username:   Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_role_at_time: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at:        Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    # NULL while session is active. Set on POST /stop-impersonate, on
    # token expiry detection, or on revoke (admin Suspend / Terminate).
    ended_at:          Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # 'stopped' | 'expired' | 'revoked' — populated when ended_at is set.
    end_reason:        Mapped[Optional[str]] = mapped_column(String(32), nullable=True)


# ---------------------------------------------------------------------------
# Auth — short-lived tokens for email verification + password reset
# ---------------------------------------------------------------------------

class MonthlyStatement(Base):
    """
    Audit row for the monthly auto-emailed LP statement. One row per
    (user, period_year, period_month). The unique constraint is the
    idempotency guarantee — the daily background task only generates
    + sends when no row exists, then INSERTs on success. A duplicate
    INSERT (from a race or a redundant trigger) blocks at the DB
    level so an LP never receives two copies of the same statement.

    `sent_at IS NULL AND error IS NOT NULL` indicates a failed send
    (SMTP error, PDF render failure, etc.); admin can inspect from
    /admin and trigger a retry — failed rows can be deleted so the
    daily task picks up the period again on the next wake.

    `recipients_json` is the list of email addresses we actually
    delivered to (snapshot at send time so if the LP later changes
    their email, the audit log still shows where we sent the
    statement). PDF bytes are NOT stored — the renderer is stateless
    and we can recompute any historical statement on demand.
    """
    __tablename__ = "monthly_statements"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "period_year", "period_month",
            name="uq_monthly_statements_user_period",
        ),
    )

    id:              Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id:         Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    period_year:     Mapped[int] = mapped_column(Integer, nullable=False)
    period_month:    Mapped[int] = mapped_column(Integer, nullable=False)
    generated_at:    Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    sent_at:         Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    recipients_json: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)
    pdf_size_bytes:  Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    error:           Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class InvestorEvent(Base):
    """
    Subscription / redemption event for an LP. One row per capital
    movement; the operator logs these as they happen.

    Today this is a passive log — NAV slice math still uses
    `User.share_pct × firm_nav` (the v1 static-share model). The
    next slice switches the NAV computation to consume these
    events via the standard fund-accounting units model:

        units_held(user)   = sum(units_delta for user's events)
        nav_per_unit(today) = current_firm_nav / sum(units_held across LPs)
        slice(user, today) = units_held × nav_per_unit
        pnl(user, today)   = slice - (sum(subscriptions) - sum(redemptions))

    Industry analog: Carta partnership unit register, CAMSonline
    mutual-fund units, SS&C subscription/redemption journal.

    Units math:
    - Subscription: `units_delta = amount / nav_per_unit` (positive)
    - Redemption:   `units_delta = -amount / nav_per_unit` (negative)
    - Operator supplies amount + nav_per_unit; backend computes the
      delta + sign. Idempotency relies on the operator NOT re-
      submitting; no DB-level unique key since legitimate same-day
      same-amount events are possible (rare but valid).

    Exception — bootstrap: `ensure_user_bootstrap` is a check-then-
    insert that two concurrent callers (e.g. two LPs loading their
    portals at once) could race, ending with two bootstrap rows for
    the same user. Doubled total_units deflates nav_per_unit fund-
    wide. The partial unique index below forces the DB to reject
    the second insert; the application code is best-effort with
    try/rollback on IntegrityError.
    """
    __tablename__ = "investor_events"
    __table_args__ = (
        Index(
            "uq_investor_events_user_bootstrap",
            "user_id", unique=True,
            postgresql_where=text("event_type = 'bootstrap'"),
        ),
    )

    id:               Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # LP fund-accounting ledger. ondelete=RESTRICT: deleting a user with
    # capital events must be a deliberate operator action (redeem first,
    # then delete) — never a silent cascade. The audit trail is the
    # authoritative record of every rupee the LP put in and pulled out.
    user_id:          Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False, index=True,
    )
    # 'subscription' (capital in) | 'redemption' (capital out) |
    # 'bootstrap' (synthetic seed event when migrating an existing
    # LP from the static-share model). Use 'bootstrap' so the
    # operator can tell which rows are real vs auto-generated.
    event_type:       Mapped[str] = mapped_column(String(16), nullable=False)
    event_date:       Mapped[datetime] = mapped_column(Date, nullable=False, index=True)
    # Cash amount in ₹. Always stored as a positive number; the sign
    # of units_delta encodes direction (subscription positive,
    # redemption negative).
    amount:           Mapped[float] = mapped_column(Numeric(16, 4), nullable=False)
    # NAV per unit at the time of the event. Operator-supplied at
    # the event date so historical events can be backdated with the
    # correct per-unit value (read from the NavDaily curve on the
    # event date).
    nav_per_unit:     Mapped[float] = mapped_column(Numeric(16, 4), nullable=False)
    # Signed units delta — positive for subscription, negative for
    # redemption. Computed at insert time as ±amount/nav_per_unit;
    # stored explicitly so reads don't re-derive on every call.
    units_delta:      Mapped[float] = mapped_column(Numeric(12, 4), nullable=False)
    note:             Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by:       Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    created_at:       Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class InvestorToken(Base):
    """
    Long-lived, revocable, public URL token for LP-facing investor
    portal access. The token IS the credential — anyone holding the
    URL `/investor/<token>` reads the LP's NAV slice + history.
    Operator mints from `/admin/users/{id}/investor-token`, then
    forwards the URL to the LP (email / WhatsApp); no LP login.

    Revocation: set `revoked_at`. Once non-null the token is dead;
    next visit returns 401. Re-issue by minting a new row (the old
    row stays for the audit trail).

    Expiry: 90-day default. Operator picks at mint time; longer is
    fine for trusted LPs. Each visit bumps `visit_count` +
    `last_visit_at` so the operator can see "this LP last looked at
    statements 3 weeks ago" from the admin UI.

    Industry analog: Carta investor portal magic-link, SS&C / GP-
    Link share-class URLs, Yieldstreet's LP-specific URL slugs.
    """
    __tablename__ = "investor_tokens"

    id:            Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # Investor URL tokens are credentials. CASCADE on user delete — the
    # token no longer has a holder and a stale URL should die with them.
    user_id:       Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    # 32-byte secrets.token_hex → 64-char string. Stored raw (same
    # convention as AuthToken) — the token is the URL slug, not a
    # password; hashing would just complicate revoke + lookup
    # without adding security since possession of the URL == access.
    token:         Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    expires_at:    Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at:    Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_visit_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    visit_count:   Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Admin-supplied label, e.g. "Mailed to LP via WhatsApp 2026-06-23"
    note:          Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Audit: which admin minted this token. Nullable so a self-mint
    # via /admin won't break if the originator has been deleted
    # later.
    created_by:    Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    created_at:    Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class AuthToken(Base):
    """
    One-time token for email verification + password reset. Single table
    with a `purpose` discriminator so we don't carry two near-identical
    schemas. Tokens are 32-byte secrets, hex-encoded, single-use, with a
    short TTL (60 min default for verify, 30 min for reset).
    """
    __tablename__ = "auth_tokens"

    id:         Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # One-time verify / reset tokens. Ephemeral by design — CASCADE on
    # user delete tears the row down with the user (no orphan rows).
    user_id:    Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    purpose:    Mapped[str] = mapped_column(String(16), nullable=False)  # 'verify' | 'reset'
    token:      Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at:    Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Watchlist — per-user named symbol groups for monitoring
# ---------------------------------------------------------------------------

class Watchlist(Base):
    """
    Watchlist owned by a single user OR shared globally (is_global=True,
    user_id=None). Operator-created lists are always per-user; the
    canonical 'Pinned' list is global — every user sees it, only
    admin / designated roles can mutate it.
    """
    __tablename__ = "watchlists"
    # The unique constraint allows multiple users to have the same name
    # (e.g. each user's own "test"). For global rows user_id is NULL and
    # the partial index below (created in the seeder) enforces a single
    # global Pinned. Postgres treats NULL as distinct in standard UNIQUE
    # so the (NULL, "Pinned") constraint doesn't collide with itself.
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_watchlist_user_name"),)

    id:         Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # user_id is NULL when the row is global (shared across all users).
    user_id:    Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    name:       Mapped[str] = mapped_column(String(64), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # is_default flags the user's primary watchlist. UI uses this to pick
    # which list a "+ Watch" affordance on /admin/options adds to.
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # is_pinned flags lists whose contents land in the "Pinned" major group
    # on Market Pulse (top of the unified grid).
    is_pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # is_global=True means this row is shared across every user. Only
    # admin / designated roles can mutate it; everyone else reads it.
    is_global: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class WatchlistItem(Base):
    """
    Single symbol inside a watchlist. Market data only — no qty / pnl
    fields; the quotes endpoint fetches LTP / bid / ask / day-change
    on demand via the broker.
    """
    __tablename__ = "watchlist_items"
    __table_args__ = (UniqueConstraint(
        "watchlist_id", "exchange", "tradingsymbol",
        name="uq_watchlist_item_unique",
    ),)

    id:            Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    watchlist_id:  Mapped[int] = mapped_column(
        Integer, ForeignKey("watchlists.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    tradingsymbol: Mapped[str] = mapped_column(String(64), nullable=False)
    exchange:      Mapped[str] = mapped_column(String(8),  nullable=False)
    # Optional operator-supplied display name. Operator can label a
    # tradeable contract (e.g. CRUDEOIL26JUNFUT) with the underlying
    # nickname they actually think in (e.g. "Crude oil"). The raw
    # tradingsymbol still drives quotes / orders; alias only affects
    # display in the watchlist grid + tooltips.
    alias:         Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    sort_order:    Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    added_at:      Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Algo — chase orders and events
# ---------------------------------------------------------------------------
# Strategy — the unit of attribution. Every AlgoOrder + every internal
# lot ledger entry ties back here, so per-strategy P&L can be computed
# without re-deriving the bucket every time. v1 model is intentionally
# thin (id, slug, name, owner, capacity_cap, target_vol, active).
# Subsequent slices add `parent_strategy_id` for sub-strategies and a
# `risk_budget_inr` for the risk officer's allocation view.
# ---------------------------------------------------------------------------

class StrategyLot(Base):
    """One entry in the per-strategy FIFO lot ledger. Opens on a
    BUY fill (long lot) or a SELL fill (short lot) attributed to a
    strategy; closes when a counter-direction fill consumes it via
    `close_lot_fifo()`.

    Why this exists — broker reports NET positions per account, but
    the strategy attribution layer needs the LOT-LEVEL trail so a
    partial close of "100 long + 100 long" cleanly debits the older
    100 in P&L terms. Without the ledger, two strategies sharing the
    same symbol on the same account would have their fills aggregated
    by the broker and the realised-pnl-by-strategy view would be
    mathematically wrong.

    The ledger is the source of truth for per-strategy P&L; the
    Strategy.realised_pnl rollup queries SUM(realized_pnl) here, not
    AlgoOrder.pnl.

    Lifecycle:
      OPEN  — created on fill; remaining_qty == qty.
      PARTIAL — close_lot_fifo consumed some qty; remaining_qty > 0.
      CLOSED — remaining_qty == 0; closed_at + realized_pnl populated.

    Industry analogue: Interactive Brokers' Trader Workstation
    "Tax Lot" ledger; Bloomberg PRM's allocation buckets.
    """
    __tablename__ = "strategy_lots"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    strategy_id: Mapped[int]     = mapped_column(
        Integer, ForeignKey("strategies.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    # The AlgoOrder that opened this lot. ON DELETE SET NULL so the
    # operator can delete an order row (rare; audit reasons) without
    # corrupting the ledger.
    open_order_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("algo_orders.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    # Account + symbol denormalised so the FIFO match query doesn't
    # have to join algo_orders. Indexed for the `(account, symbol)`
    # lookup that `close_lot_fifo()` runs on every closing fill.
    account: Mapped[str]         = mapped_column(String(32), nullable=False)
    symbol: Mapped[str]          = mapped_column(String(64), nullable=False)
    exchange: Mapped[str]        = mapped_column(String(8),  nullable=False)
    # Direction of the lot: 'B' = long (opened via BUY), 'S' = short
    # (opened via SELL). The closing-side direction is implicit (an
    # opposite-side fill closes the lot).
    side: Mapped[str]            = mapped_column(String(1), nullable=False)
    qty: Mapped[int]             = mapped_column(Integer, nullable=False)
    remaining_qty: Mapped[int]   = mapped_column(Integer, nullable=False)
    open_price: Mapped[float]    = mapped_column(Numeric(12, 4), nullable=False)
    # Average closing price across every partial that consumed this
    # lot. NULL while OPEN; weighted-average once any qty closes.
    close_price: Mapped[Optional[float]] = mapped_column(Numeric(12, 4), nullable=True)
    # Cumulative realised pnl across every close against this lot.
    # Stays at 0 while OPEN; sums up the per-partial pnl ((close -
    # open) × qty_closed × sign) as closes happen.
    realized_pnl: Mapped[float]  = mapped_column(
        Numeric(14, 2), nullable=False, default=0.0, server_default="0.0",
    )
    opened_at: Mapped[datetime]  = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    closed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    __table_args__ = (
        # FIFO match query — find the oldest open lot for this
        # (strategy, account, symbol, side). Indexed composite makes
        # this O(log n) instead of O(rows in strategy_lots).
        Index("ix_strategy_lots_open",
              "strategy_id", "account", "symbol", "side", "remaining_qty",
              "opened_at"),
    )


class NavDaily(Base):
    """Daily firm-level NAV snapshot. Written by `_task_nav_compute`
    at 16:00 IST (15 min after the per-strategy snapshot task) so the
    day's broker positions + funds are settled.

    NAV calculation (v1, firm-aggregate):

        cash_total      = Σ available_margin + cash across all accounts
        positions_mtm   = Σ quantity × last_price for every open position
                          (long > 0, short < 0 → naturally signed)
        holdings_mtm    = Σ quantity × last_price for every equity holding
        nav             = cash_total + positions_mtm + holdings_mtm

    Stored in ₹ (no normalisation — Cat-III AIF reporting is INR-
    denominated). Unique on `as_of_date` so manual re-runs (operator
    triggers via /admin/exec or background task restart) upsert cleanly.

    Per-investor slicing is a separate slice — this table holds the
    firm-aggregate number; the slice helper combines it with the
    User table's `share_pct` to compute each LP's portion of NAV.

    SEBI Cat-III audit horizon is 8 years — keep this table forever;
    cleanup is unnecessary (~365 rows per year, ~3000 rows lifetime).
    """
    __tablename__ = "nav_daily"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    as_of_date: Mapped[datetime] = mapped_column(Date, nullable=False, unique=True, index=True)
    nav: Mapped[float]           = mapped_column(Numeric(18, 2), nullable=False)
    cash_total: Mapped[float]    = mapped_column(Numeric(18, 2), nullable=False, default=0.0)
    positions_mtm: Mapped[float] = mapped_column(Numeric(18, 2), nullable=False, default=0.0)
    holdings_mtm: Mapped[float]  = mapped_column(Numeric(18, 2), nullable=False, default=0.0)
    # Snapshot of which accounts contributed — JSON list of broker
    # account codes that the daily aggregate covered. Forensic: if
    # an account was offline when the snapshot ran, it's noted here
    # so the row's NAV is interpretable.
    accounts_snapshot: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]",
    )
    # Free-form note (e.g. "broker outage 14:30-15:45 — DH3747 excluded").
    # Operator-editable via /admin/exec → "Manual NAV adjustment" surface
    # (slice 7k).
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class StrategySnapshot(Base):
    """Daily roll-up per strategy. One row per (strategy_id, as_of_date).
    Written by the 15:45 IST background task — captures the day's
    realised + unrealised P&L + open notional so the per-strategy P&L
    chart on /strategies/{slug} can plot a time series without
    re-aggregating the full lot ledger on every page load.

    The snapshot daemon runs at 15:45 IST (5 min after NSE equity
    close) so the day's closes are settled. MCX positions still have
    unrealised exposure overnight; that's captured in the next day's
    snapshot at 15:45 the following day. Acceptable lag for a chart
    that's labelled "EOD" anyway.

    Slice 7a ships the table; slice 7b wires the background task +
    chart UI.
    """
    __tablename__ = "strategy_snapshots"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    strategy_id: Mapped[int]     = mapped_column(
        Integer, ForeignKey("strategies.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    as_of_date: Mapped[datetime] = mapped_column(
        Date, nullable=False, index=True,
    )
    open_lots_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    open_notional:   Mapped[float] = mapped_column(Numeric(18, 2), nullable=False, default=0.0)
    realised_pnl:    Mapped[float] = mapped_column(Numeric(14, 2), nullable=False, default=0.0)
    unrealised_pnl:  Mapped[float] = mapped_column(Numeric(14, 2), nullable=False, default=0.0)
    margin_allocated: Mapped[Optional[float]] = mapped_column(Numeric(14, 2), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint("strategy_id", "as_of_date", name="uq_strategy_snap_pair"),
        # ix_strategy_snapshots_date (singleton as_of_date index) was
        # dropped in slice T-8d — the unique constraint on (strategy_id,
        # as_of_date) already covers every point-lookup. DROP in init_db.
    )


class Strategy(Base):
    """A named bucket for attribution. One trader can own multiple
    strategies; orders + lots tie back via `strategy_id`.

    Slug is the operator-facing stable identifier (used in URLs +
    backend audit log filters). Name is the human label that shows
    on dropdowns + P&L surfaces. `owner_user_id` controls who can
    edit the strategy via the cap matrix's `manage_own_strategies`
    cap; the trader user must also have this strategy in their
    `assigned_strategies` list for execution / write privileges.

    Slug uniqueness is firm-wide — a fund has at most one strategy
    called `nifty-mean-reversion`, regardless of owner. Indexed
    lookups by slug from the UI's strategy picker + by owner_user_id
    from the per-user strategy list.
    """
    __tablename__ = "strategies"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    slug: Mapped[str]            = mapped_column(String(40), unique=True, nullable=False, index=True)
    name: Mapped[str]            = mapped_column(String(120), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Owning user — drives the manage_own_strategies cap check. NULL
    # for firm-managed strategies (admin-only) — every other case
    # carries the trader's user_id.
    owner_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    # Notional cap — operator-defined ceiling on open position
    # notional for this strategy. Risk officers use it to enforce
    # per-strategy budgets without touching account-level margin.
    # NULL = no cap.
    capacity_cap_inr: Mapped[Optional[float]] = mapped_column(Numeric(18, 2), nullable=True)
    # Target volatility (annualised, decimal fraction — 0.15 = 15%).
    # Informational for the per-strategy NAV view; used in slice 7's
    # vol-targeting sizing helper. NULL = no target.
    target_volatility: Mapped[Optional[float]] = mapped_column(Numeric(8, 4), nullable=True)
    is_active: Mapped[bool]      = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------

# 2026-09-27 audit fix — full terminal-status vocabulary for AlgoOrder.status
# (informational/query use — e.g. "is this row done, one way or another").
# NOT the set used to guard against a late/duplicate status write — see
# ALGO_ORDER_FINAL_STATUSES below for that.
ALGO_ORDER_TERMINAL_STATUSES: frozenset[str] = frozenset({
    "FILLED", "CANCELLED", "REJECTED", "UNFILLED", "CANCEL_FAILED",
})

# The narrower subset of the above from which NO further status write may
# ever be accepted. CANCELLED/CANCEL_FAILED/UNFILLED are deliberately
# EXCLUDED: a cancel can fail or a row can be marked unfilled/cancelled
# while the broker-side order is still resting live (see fac3df18 — chase
# never places a replacement order without confirming the cancel landed,
# precisely because a "failed" cancel can still fill later). A late,
# broker-confirmed FILLED postback arriving after one of these must still
# be applied, or the row is permanently wrong and no TP arm / ledger write
# ever happens for a real fill — a live-money bug, not just a UI staleness
# bug. Only FILLED (can never un-fill) and REJECTED (broker refused the
# order outright, nothing can still happen to it) are truly final. Shared
# by every fill-detection/status-transition write-guard (postback handlers,
# chase's terminal-update); admin reconcile does NOT use this guard — it is
# the repair path that corrects stuck rows from broker truth and must be
# able to write any status. See orders_postback.py:_sync_apply_row_status /
# _pb_apply_status_to_row, chase.py:_chase_apply_terminal_mutation.
ALGO_ORDER_FINAL_STATUSES: frozenset[str] = frozenset({"FILLED", "REJECTED"})


class AlgoOrder(Base):
    __tablename__ = "algo_orders"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    account: Mapped[str]         = mapped_column(String(32), nullable=False)
    symbol: Mapped[str]          = mapped_column(String(64), nullable=False)
    exchange: Mapped[str]        = mapped_column(
        String(8), nullable=False, default="NFO", server_default="NFO",
    )
    transaction_type: Mapped[str] = mapped_column(String(4), nullable=False)  # BUY/SELL
    quantity: Mapped[int]        = mapped_column(Integer, nullable=False)
    # Sprint B (audit #4) — cumulative filled qty across partials.
    # 0 → nothing filled yet. On chase terminal-fill this equals
    # `quantity`. On partial fills it accumulates so downstream
    # readers know how much actually traded vs the unfilled
    # residual. Distinct from `quantity` (the ORIGINAL ask) so the
    # template-attach path can size exit GTTs against the actual
    # filled amount, not over-size.
    filled_quantity: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    initial_price: Mapped[float] = mapped_column(Numeric(16, 4), nullable=True)
    # Audit fix (M-6) — the chase loop's cancel-and-replace updates
    # the broker's limit price every iteration, but pre-fix the only
    # record was the `detail` text ("chase #2 limit=₹181"). The
    # ChaseCard rendered `initial_price` (the FIRST attempt's price)
    # which read as misleadingly stale after 3 iterations. Now the
    # chase loop writes `current_limit` on every `_sync_algo_order_id`
    # so the UI can show the live re-quoted price. NULL when the
    # chase has never re-quoted (still at initial_price).
    current_limit: Mapped[float] = mapped_column(Numeric(16, 4), nullable=True)
    fill_price: Mapped[float]    = mapped_column(Numeric(16, 4), nullable=True)
    attempts: Mapped[int]        = mapped_column(Integer, nullable=False, default=0)
    slippage: Mapped[float]      = mapped_column(Numeric(16, 4), nullable=True)
    status: Mapped[str]          = mapped_column(String(16), nullable=False, default="OPEN", index=True)
    engine: Mapped[str]          = mapped_column(
        String(16), nullable=False, default="manual", server_default="manual",
    )  # sim/paper/live/replay/shadow/expiry/manual
    mode: Mapped[str]            = mapped_column(String(8), nullable=False, default="live", index=True)  # sim/paper/live/replay/shadow
    # Which agent originated this order. NULL for rows written before this
    # column existed (pre-migration), and for orders whose origin can't be
    # determined (e.g. legacy /place path that predates the manual agent).
    agent_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("agents.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    # Indexed — chase.py terminal events (fill / unfill / chase_failed)
    # query `WHERE broker_order_id = ?` on every real broker fill, and
    # postback handlers in routes/orders.py do the same. Without the
    # index that's a seq-scan on a growing append-only table.
    broker_order_id: Mapped[Optional[str]] = mapped_column(
        String(32), nullable=True, index=True,
    )
    # Audit cross-reference — the request UUID stamped by AuditMiddleware
    # for the HTTP request that created this row. Lets /admin/history
    # link each Orders row directly to /admin/audit?request_id=…
    # showing the full forensic context (actor, response status, full
    # path, downstream rows that share the same request). Indexed for
    # the drill-through filter.
    request_id: Mapped[Optional[str]] = mapped_column(
        String(36), nullable=True, index=True,
    )
    detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    expiry_date: Mapped[Optional[datetime]] = mapped_column(Date, nullable=True)
    # Auto profit-target — set once at order creation; engine arms a child
    # TP order on fill.  Exactly one of target_pct / target_abs is set
    # (or both may be None to opt out of the TP feature).
    target_pct: Mapped[Optional[float]] = mapped_column(Numeric(8, 4), nullable=True)
    target_abs: Mapped[Optional[float]] = mapped_column(Numeric(16, 4), nullable=True)
    # parent_order_id links a take-profit child row back to the originating
    # parent AlgoOrder.  NULL on parent rows; set on every TP child so
    # idempotency checks can skip duplicate TP creation.
    parent_order_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("algo_orders.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    # `template_id` removed (Bracket/Template-GTT removal, T3.6,
    # 2026-11) along with the `order_templates` table it pointed at —
    # HISTORICAL (template pipeline removed, T3.1, 2026-11): it used to be
    # captured at submit time so the postback handler could fire the
    # now-removed `apply_plan_live(template, actual_fill_price)` when
    # the parent flips to FILLED; that pipeline was deleted in T3.1.
    # Parent product code — needed at template-attach time so exit
    # GTTs inherit the right product. NRML for F&O / commodity carry,
    # MIS for intraday equity / F&O, CNC for cash-equity delivery.
    # Without this column the postback handler defaulted every exit
    # leg to NRML, which Kite rejects on MIS equity day-trades after
    # 3:20 PM (auto-square-off) and silently leaves operator with
    # unwanted overnight positions.
    product: Mapped[str] = mapped_column(
        String(8), nullable=False, default="NRML", server_default="NRML",
    )
    # `attached_gtts_json` removed (Bracket/Template-GTT removal, T3.6,
    # 2026-11) — it used to carry the JSON list of {broker, gtt_id,
    # label} dicts returned by the removed `apply_plan_live` after the parent
    # filled; that pipeline was deleted in T3.1.
    # 2026-10-23 chase robustness — JSON list[str] of every broker_order_id
    # this row has ever superseded via cancel-and-replace, oldest-first.
    # Written directly (chase.py:_ch_append_superseded_id) at cancel-confirm
    # time — BEFORE the replacement order is placed — not derived from
    # algo_order_events (that table is a batched, on_full="drop" queue, and
    # misses the rejected_continue/cancelled_continue replacement paths
    # entirely). Authoritative fix for the frontend's duplicate-open-order-
    # card race (OrderBook.svelte already feature-detects this field): by
    # the time a cancel-and-replace's NEW order is visible broker-side, the
    # OLD id is already flagged here. NULL/empty for a never-chased or
    # single-attempt row.
    superseded_broker_order_ids_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # `template_hold_override` removed (Bracket/Template-GTT removal,
    # T3.6, 2026-11) — it used to be a per-ticket override for the
    # template-exit hold gate (True held, False released, None = global
    # switch); that gate (`HoldCategory.TEMPLATE_EXIT`) was removed in
    # T3.1.
    # Hold state for automated orders (see order_hold.py): JSON with category,
    # reason, override, price policy, and held_at. NULL for orders never held.
    hold_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # `template_overrides_json` removed (Bracket/Template-GTT removal,
    # T3.6, 2026-11) — it used to carry per-order template parameter
    # overrides (tp_pct / sl_pct / wing_premium_pct / wing_strike_offset)
    # read back by the postback handler and passed to
    # `apply_template_to_order`; that pipeline was deleted in T3.1.
    # basket_tag groups the legs of a single basket submission.  Carried
    # through to kite.place_order(tag=…) so the broker also groups them.
    basket_tag: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # M11 — intent tag for chase recovery. NULL = normal open order;
    # "close" = position-close chase that must bypass the 50-lot ceiling on recovery.
    intent: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    # GTT order ID returned by the broker after GTT placement. Stored so
    # cancellation and status checks can reference the broker's GTT handle
    # without a separate lookup. NULL when no GTT has been placed.
    gtt_order_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )
    filled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # Chase timing fields — written by _sync_algo_order_id on every
    # cancel-and-replace so the chase panel can display a live countdown
    # to the next re-quote. Both are Unix epoch seconds (float). NULL
    # on rows created before this migration and on non-chased orders.
    last_attempt_at: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    next_attempt_at: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Configured interval between re-quotes (seconds). Persisted so the
    # UI countdown doesn't need to re-derive it from /admin/settings.
    interval_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Slice 6 — attribution v1. Optional foreign key to strategies.id.
    # Nullable so existing rows (created before the slice 6 deploy)
    # keep validating without a backfill, and so the order-place path
    # can omit it during operator-driven manual entry while the picker
    # UI rolls out. The chase + agent-fire paths populate it from the
    # parent agent's strategy_id (when set) so attribution flows
    # automatically through automated orders. Tightening to NOT NULL
    # happens after slice 7 ships the lot ledger.
    strategy_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("strategies.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )

    # Sprint 1a (docs/proposals/ORDER_LIFECYCLE_DATA_MODEL.md §2.2/§7.1) —
    # additive schema foundation for the unified order-lifecycle model.
    # All four columns below are nullable, no-default, no-backfill: existing
    # rows simply read NULL. Nothing writes `chase_session_id`/`oco_pair_id`/
    # `algo_id` yet (Sprint 1b+ wiring); `source` and `algo_id` are the only
    # two with any writer at all so far (see settings `compliance.algo_id`
    # and the orders-page audit note on `source`).
    #
    # Orthogonal to the existing `engine` column (sim/paper/live/replay/
    # shadow/expiry/manual) — `source` instead tags WHICH CODE PATH created
    # the row (ticket / basket / agent / chase / template_exit / ...).
    source: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    # Groups chase attempts across cancel-and-replace cycles so a future
    # UI/audit can show "chase session A1 → 3 attempts → filled" without
    # inferring it from timing alone. String (not int) — matches the
    # existing `request_id` UUID-string convention on this same model.
    chase_session_id: Mapped[Optional[str]] = mapped_column(
        String(36), nullable=True, index=True,
    )
    # Self-referencing link for a native two-leg OCO pair (relevant to
    # brokers — e.g. Groww — that need two separate AlgoOrder rows to
    # describe one OCO relationship; Kite/Dhan express OCO as a single
    # native two-leg GTT and don't need this). Added as a plain nullable
    # FK; the proposal calls for the Postgres constraint itself to be
    # added NOT VALID on existing (non-empty) deployments — see
    # `_migrate_algo_orders_sprint1a_columns` in database.py — since a
    # fresh `create_all()` table has no rows to validate against anyway.
    oco_pair_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("algo_orders.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    # SEBI-style algo ID tag. Sourced from the single `compliance.algo_id`
    # DB-backed setting (empty-string placeholder today) — no order-
    # placement code reads/writes this column yet; that wiring is Sprint 1b,
    # gated on `source` tagging being wired up first.
    algo_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)

    # MCP audit linkage — the request_id (12-hex-char token_hex(6)) minted
    # by backend.api.routes.lab.place_order for its mcp_audit row.
    # Distinct from `request_id` above, which holds the AuditMiddleware
    # HTTP-request UUID and drives the M13 idempotency check — the two
    # are independent identifiers from independent code paths. Lets
    # /admin/research's Audit tab join an mcp_audit row directly to the
    # AlgoOrder it created. Nullable: only set on MCP-sourced tickets
    # (source="mcp"); every other order path leaves this NULL.
    mcp_request_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)

    # Sprint E (audit #7) — composite (mode, status) index. The trail-
    # stop poller, OCO pair-watcher, and paper recovery all hit
    # `WHERE mode = ? AND status = ?` on every cycle. With only the
    # single-column indexes Postgres uses one and filters in memory;
    # the composite lets it drop straight to the matching rows. ~µs
    # impact on the small dev DB but matters as algo_orders grows.
    __table_args__ = (
        Index("ix_algo_orders_mode_status", "mode", "status"),
        Index("ix_algo_orders_account_symbol", "account", "symbol"),
    )


class AlgoEvent(Base):
    __tablename__ = "algo_events"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    algo_order_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("algo_orders.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    event_type: Mapped[str]      = mapped_column(String(32), nullable=False)
    detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    timestamp: Mapped[datetime]  = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )


class FoEntryBaseline(Base):
    """Real underlying-market price captured at the moment of an F&O
    (option OR future) fill -- one row per qualifying fill, written by
    `backend/api/algo/entry_baseline.py:schedule_entry_baseline_capture()`
    from the single postback/chase/reconcile choke point
    `orders_postback.py:_pb_write_ledger_fills`.

    Captured on EVERY qualifying live fill regardless of whether it
    opens, adds to, reduces, or closes a position -- there is
    deliberately no "is this the opening fill" filter at write time (see
    the module docstring in `entry_baseline.py` for why). Two
    consumers read this table:

      1. `positions.py:_enrich_model_day_pnl` -- for a same-day-opened
         OPTION leg with no `daily_book` settlement baseline yet, this
         table supplies an entry-session σ-calibration baseline
         (`S_base`/`ltp_base`). Selected at READ time by picking the
         most-recent row for `(account, symbol, session_date=today)`
         whose `side` matches the position's CURRENT qty sign -- this
         one rule excludes a reducing/closing fill (its side is opposite
         the resulting position's sign) with no extra bookkeeping.
      2. `payoff_clip.py` -- for ANY transition frame's day (not just
         today's), overlays the REAL order(s) that caused that frame
         (side/quantity/fill price) instead of the resulting position
         state, and anchors the chart's spot marker to the real
         underlying price at fill time instead of a fabricated
         strike-mean placeholder.

    `underlying_exchange`/`underlying_symbol`/`underlying_price` are
    NULLABLE -- a quote failure, a cold anchor resolution, or the
    staleness guard (a late capture, e.g. from the 5s postback-followup
    or chase-reconcile paths, must never be calibrated against a spot
    fetched long after the real fill) means this fill's own order-shape
    info (side/quantity/fill_price) is still captured and useful for
    consumer 2's order overlay, even with no real spot resolved for
    consumer 1 or the chart's spot marker. For a FUTURES fill the
    future's own `fill_price` IS the underlying reference (this
    codebase's own established convention -- see
    `positions.py:_model_price_futures_leg`'s "a future's basis to spot
    is assumed constant" docstring) -- never a second quote fetch.

    `algo_order_id` is UNIQUE and NULLABLE (nullable added 2026-12,
    reconciliation follow-up below) -- the idempotency key against
    duplicate postback delivery for the LIVE capture path (`INSERT ...
    ON CONFLICT (algo_order_id) DO NOTHING`). `session_date` is derived
    via `expiry_freeze.session_date_of(filled_at)`, never a naive
    `.date()` -- MCX-evening-session-safe, consistent with every other
    "which trading session" question in this codebase.

    **Two independent write paths, two independent idempotency keys
    (2026-12 addition -- `backend/api/algo/entry_baseline_reconcile.py`)**:
    the live postback-triggered capture above only ever sees a fill that
    passed through THIS platform's own order-tracking flow
    (`_pb_write_ledger_fills`). A real, confirmed gap -- 37% of historical
    F&O trades (683 of 1,860) predate the first `AlgoOrder` row ever
    created, and the operator has confirmed trades are still sometimes
    placed manually via the Kite app directly, outside this platform's
    flow, ON AN ONGOING BASIS -- means that gap never closes on its own.
    `entry_baseline_reconcile.py` closes both the one-off historical
    backlog and the ongoing gap with ONE mechanism: it detects real
    POSITION-CHANGE TRANSITIONS (the same day-over-day `daily_book` diff
    `payoff_clip.py:reconstruct_position_timeline()` already performs --
    reused wholesale, never re-implemented) that have no
    `fo_entry_baselines` row yet, and backfills exactly ONE row per
    transition from the Kite tradebook (`broker_pnl_history`), using the
    LAST contributing trade's own timestamp as the capture moment (a
    transition can be composed of several individual fills/orders; this
    deliberately does NOT write one row per raw trade).

      - `algo_order_id` is `NULL` for every reconcile-path row (it has no
        AlgoOrder at all) -- the live path's own `ON CONFLICT
        (algo_order_id) DO NOTHING` idempotency is unaffected: Postgres
        and SQLite both treat every NULL as distinct under a UNIQUE
        constraint, so any number of NULL rows can coexist without
        colliding with each other or with a real `algo_order_id`.
      - `reconcile_key` (nullable, UNIQUE) is the reconcile path's OWN
        idempotency key -- `f"{account}|{symbol}|{session_date.isoformat()}"`,
        the transition's own natural identity (the same triple
        `TimelineFrame`/this table's own lookup index already use), NOT
        `trade_id`. A transition is the unit of work, not a trade -- a
        late-posted trade on a re-sync can change which trade was "last"
        for an ALREADY-captured transition without that transition being
        genuinely new, so `trade_id` must never be the dedup key.
      - `trade_id` (nullable, NOT unique) is purely forensic -- the last
        contributing trade's own id, for traceability only.

    See `entry_baseline_reconcile.py`'s own module docstring for the full
    design (batch pacing, the 25-day window bound vs `payoff_clip.MAX_FRAMES`,
    Kite-only scope, and the historical-spot-resolution degrade rule)."""
    __tablename__ = "fo_entry_baselines"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    algo_order_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("algo_orders.id", ondelete="CASCADE"), nullable=True,
    )
    account: Mapped[str]  = mapped_column(String(32), nullable=False)
    symbol: Mapped[str]   = mapped_column(String(64), nullable=False)
    exchange: Mapped[str] = mapped_column(String(8), nullable=False)
    side: Mapped[str]     = mapped_column(String(4), nullable=False)  # BUY/SELL
    # Contracts for THIS transition -- never lots. For the live path this
    # is one fill's own traded quantity; for the reconcile path (2026-12)
    # it is the NET signed quantity change (|curr_qty - prev_qty| from the
    # daily_book diff) the transition represents, which may be the sum of
    # several individual trades. Combined with `side` this gives the
    # signed trade size for an order-shaped overlay either way.
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    fill_price: Mapped[float] = mapped_column(Numeric(16, 4), nullable=False)
    underlying_exchange: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    underlying_symbol: Mapped[Optional[str]]   = mapped_column(String(64), nullable=True)
    underlying_price: Mapped[Optional[float]]  = mapped_column(Numeric(16, 4), nullable=True)
    filled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    session_date: Mapped[date] = mapped_column(Date, nullable=False)
    # Which caller captured this fill -- "kite_postback" / "dhan_groww_postback"
    # / "chase_terminal" / "order_truth_reconcile" / "tradebook_reconcile"
    # (2026-12, the day-level backfill/outside-platform-trade mechanism
    # above) -- forensic only.
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    # Forensic only (2026-12) -- the last contributing Kite tradebook
    # trade's own `trade_id` for a reconcile-path row; always NULL for a
    # live-path row (not cheaply available at postback time; see this
    # column's own idempotency note above -- it is NEVER the dedup key).
    trade_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # The reconcile path's OWN idempotency key (2026-12) -- see the class
    # docstring's "Two independent write paths" section. Always NULL for
    # a live-path row.
    reconcile_key: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)

    __table_args__ = (
        UniqueConstraint("algo_order_id", name="uq_fo_entry_baselines_algo_order_id"),
        UniqueConstraint("reconcile_key", name="uq_fo_entry_baselines_reconcile_key"),
        # Backs both consumers' lookups -- `(account, symbol, session_date)`
        # is the shared key shape `entry_baseline.fetch_entry_baseline_rows()`
        # queries on; `side` is filtered in Python (small per-key row count).
        Index(
            "ix_fo_entry_baselines_acct_sym_session",
            "account", "symbol", "session_date",
        ),
    )


class AlgoOrderEvent(Base):
    """Append-only per-order timeline. One row per state transition so
    operators have a full audit trail (placed → chase_modify × N → fill /
    unfill / reject) without overwriting AlgoOrder.detail."""
    __tablename__ = "algo_order_events"

    id: Mapped[int]       = mapped_column(primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("algo_orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ts: Mapped[datetime]  = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    # kind ∈ placed | chase_modify | fill | unfill | reject | cancel |
    #         postback | margin_check | preflight_ok | preflight_block | error
    kind: Mapped[str]     = mapped_column(String(32), nullable=False)
    # Human-readable one-liner: "chase #2 limit=₹181"
    message: Mapped[str]  = mapped_column(String(500), nullable=False, default="")
    # Structured detail (limit, qty, slippage, broker_response, …). Nullable.
    payload_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Sprint 1a (docs/proposals/ORDER_LIFECYCLE_DATA_MODEL.md §2.3) — the
    # broker order id as of THIS event, distinct from the parent AlgoOrder's
    # current `broker_order_id` (which chase's cancel-and-replace mutates
    # over time). Nullable, no backfill: existing event rows read NULL.
    # Nothing writes this yet — additive schema only, Sprint 1b wires it.
    broker_order_id_at_event: Mapped[Optional[str]] = mapped_column(
        String(32), nullable=True,
    )


# ---------------------------------------------------------------------------
# Agent Framework — Conditions → Alerts → Actions
# ---------------------------------------------------------------------------

class Agent(Base):
    __tablename__ = "agents"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    # `slug` is the short, unique, machine-friendly identifier (e.g.
    # "loss-positions-total"). Used in URLs + API paths + condition
    # references. Stable across renames.
    slug: Mapped[str]            = mapped_column(String(64), unique=True, nullable=False, index=True)
    # `name` is the human-readable display name shown in alerts +
    # in the agent list (e.g. "Positions total loss guardrail").
    name: Mapped[str]            = mapped_column(String(128), nullable=False)
    # `long_name` is a structured 3-part descriptor encoding the
    # agent's condition / alert / action profile, separated by ` - `.
    # Example: "positions-total-loss-thresholds - critical-multi - alert-only"
    # Format helps operators scan a long agent list and immediately see
    # what each agent does without expanding the row. Optional for
    # custom agents (the editor surfaces it as a field), required for
    # every built-in agent.
    long_name: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # cli_source — the raw CLI/text-grammar source an operator authored this
    # agent from, if any (Sprint 1 of the CLI-grammar-authoring effort).
    # NULL for every agent created via the existing form/JSON UI path —
    # purely additive, display-only provenance; nothing reads it yet.
    cli_source: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # group_name — Sprint 7 of the CLI-grammar-authoring effort
    # (`#group=...` directive). Purely organisational metadata for
    # grouping agents on /agents and in the CLI editor — distinct from
    # `topic` below, which has a real execution-time effect (topic-scoped
    # tier suppression). NULL = ungrouped. The attribute is named
    # `group_name` (not `group`) because `GROUP` is a reserved SQL
    # keyword; the API-facing JSON field is still called `group` — see
    # backend/api/routes/agents.py's request/response mapping.
    group_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    # Condition tree (AND/OR/NOT with account selection)
    conditions: Mapped[dict]     = mapped_column(JSONB, nullable=False, default=dict)

    # Alert channels
    events: Mapped[list]         = mapped_column(JSONB, nullable=False, default=list)

    # Actions (empty list = alert-only)
    actions: Mapped[list]        = mapped_column(JSONB, nullable=False, default=list)

    # Server-evaluated GIVEN bindings (RamboQL Part 2, 2026-10) — a list
    # of `{"name": str, "expr": str}` dicts, in declaration order, for
    # every OPERATOR-BASED GIVEN binding the CLI compiler produced (a
    # pure-alias binding — bare metric@scope, no operator — never
    # reaches here; it still compiles to client-side AST substitution).
    # Evaluated once per tick, per-agent, by
    # `agent_engine._cycle_evaluate_given_bindings()` — see that
    # function's own docstring. Nullable (additive `ADD COLUMN`
    # migration on an existing table, same convention as `cli_source`/
    # `group_name`/`bracket_config` — no DB-level default, so existing
    # rows read back as `None`). `agent_engine.py`'s own
    # `getattr(agent, 'given', None) or []` already treats `None`
    # exactly like an empty/absent list.
    given: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)

    # Unconditional preamble (grammar-unification plan, 2026-10) — a list
    # of `{"type": "alert", "events": [...]}` or `{"type": <action_type>,
    # "params": {...}}` dicts, in declaration order, for every statement
    # the operator wrote BEFORE `WHEN` (or the whole statement, when
    # there's no `WHEN` at all). Compiled by the frontend's
    # `compilePreambleClause` — see that function's own docstring for the
    # exact shape. NULL/empty for every agent predating this feature
    # (nullable additive `ADD COLUMN`, same convention as `given`/
    # `cli_source`/`group_name` — no DB-level default). Executed by
    # `agent_engine._cycle_run_preamble()`: `log`/`help`/`alert` entries
    # run every poll cycle; every other entry (`order`/`close_position`/
    # `cancel_order`/`bracket`/etc.) fires at most once per agent
    # activation, gated by `preamble_fired_at` below.
    preamble: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)

    # Once-per-activation marker for `preamble`'s side-effecting entries
    # (see `agent_engine._cycle_claim_preamble_activation()`). NULL means
    # "not yet fired since the last real activation" — set to the firing
    # timestamp the first time a side-effecting preamble entry runs after
    # activation, via an atomic conditional UPDATE (claim-then-fire, not
    # fire-then-claim — see that function's own docstring for why).
    # Reset back to NULL by `routes/agents.py:_age_set_status()` only on
    # a genuine inactive/paused -> active transition, never on the
    # internal cooldown->active flip `_cycle_persist_untriggered_state`
    # performs every tick (that is not a real re-activation).
    preamble_fired_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)

    # Windowed (repeating) cooldown-last-fired marker for `preamble`'s
    # `alert`/non-debug `log` entries — see
    # `agent_engine._cycle_preamble_alert_cooldown_ready()`. Deliberately
    # a SEPARATE column from `preamble_fired_at` above, not a reuse of
    # it: `preamble_fired_at` is a permanent "fired once, never again"
    # marker (order/close_position/etc.); this one is a "fired, then
    # eligible again after `cooldown_minutes`" repeating window — sharing
    # one field between those two gating shapes would corrupt one or the
    # other (a repeating alert write would un-claim the once-per-
    # activation marker's `IS NULL` check; a one-time order claim would
    # wrongly seed the alert cooldown's "last fired" clock). NULL means
    # "never fired" (always eligible). Reset to NULL by
    # `routes/agents.py:_age_set_status()` on the same real activation
    # transition that resets `preamble_fired_at`, so a fresh activation
    # alerts immediately rather than inheriting a stale cooldown clock
    # from a PRIOR activation's last alert.
    preamble_alert_last_fired_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)

    # Grammar-unification plan, Design item 0.C (2026-10) — True only
    # when the frontend compiler's `compileAgentStmt` produced this
    # row's `events` from a genuine DO-level `alert(...)` call
    # (`doResult.events.length > 0`), never from a seed/form-UI default
    # channel list. Lets `agent_engine._ae_dispatch_survivor_entry` skip
    # the automatic `_v2_send_rich_alert()` kind/threshold table and let
    # the operator's own explicit alert config fire instead via the
    # normal `events.dispatch()` path — safely, because this flag can
    # only be True for a genuinely new DSL-authored `alert()` call, never
    # retroactively true for any pre-existing seeded/form-authored agent
    # (every `loss-*` builtin ships a non-empty `events` list by seed
    # default, unrelated to any DO `alert(...)` call — see section 7 of
    # `backend/tests/test_agent_preamble_execution.py` for why a bare
    # `bool(agent.events)` check was rejected as the discriminator; a
    # CLAUDE.md entry covering this lands with this item's doc-sync pass).
    # `server_default='false'` so an `ADD COLUMN ... NOT NULL` migration
    # on an existing populated table doesn't fail.
    has_explicit_alert: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default='false')

    # Evaluation config
    scope: Mapped[str]           = mapped_column(String(16), nullable=False, default="per_account")
    schedule: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, default="market_hours")
    cooldown_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=30)

    # Time-of-day gate. When set ("HH:MM" 24-hour IST), the agent only
    # evaluates / fires during a small window around this wall-clock
    # time once per IST date — useful for "fire at 14:30 IST every
    # expiry day" close-position agents, EOD summaries, etc.
    # NULL = no time gate (legacy behaviour — evaluated every tick).
    # Stored as a string so DB doesn't need timezone-aware TIME WITH
    # ZONE handling; engine parses "HH:MM" at evaluation time.
    fire_at_time: Mapped[Optional[str]] = mapped_column(String(5), nullable=True)

    # Per-agent trade routing — paper / live. Per-agent override
    # consulted by actions._resolve_mode AFTER the dev / shadow gates;
    # default seeded from execution.default_agent_trade_mode at create
    # time. Keeps the master execution.paper_trading_mode kill-switch
    # working as a global "force paper" override.
    trade_mode: Mapped[str]      = mapped_column(String(8), nullable=False, default="paper")

    # ── Sprint 3 (auto-close-short-option plan) — generic per-agent
    #    hold/release infra, reusable by any future action-firing agent,
    #    not only the one this plan eventually seeds ──────────────────
    #
    # require_release — when True, a `close_position` action fired by
    # THIS agent in LIVE mode (see `_dispatch_live_action`'s hold check
    # in actions.py) is staged as a HELD AlgoOrder
    # (HoldCategory.AGENT_CLOSE) instead of being sent to the broker.
    # `server_default='false'` for the same reason `has_explicit_alert`
    # has one — a `NOT NULL` boolean needs a DDL-level default to
    # `ADD COLUMN` on an already-populated table; every pre-existing
    # row reads back `False` (unchanged behaviour), never `NULL`
    # (no ambiguous tri-state for a safety-relevant switch).
    #
    # release_timeout_minutes — when set (and require_release is True),
    # the staged hold auto-releases this many minutes after it was
    # staged (see order_hold.hold_record's `auto_release_at`). `None`
    # (the default) means "never auto-releases" — stays held until an
    # explicit operator action via /api/orders/held/{id}/release.
    # Nullable, no DB default, matching `priority`'s own convention —
    # `None` is itself a valid, meaningful value here, not "unset".
    #
    # Both columns are DELIBERATELY absent from `update_agent`'s field
    # allow-list (routes/agents.py) and from `_AI_REFINE_WRITABLE_
    # FIELDS` — an ordinary PUT edit or an AI-refine must never be able
    # to silently flip this safety switch. They can only be set at
    # agent-creation time (or by a direct DB/admin action).
    require_release: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default='false')
    release_timeout_minutes: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True)

    # events_operator_edited (audit finding #8, 2026-11-24) — set True
    # the first time an operator PUTs a non-None `events` value for
    # this agent via `update_agent` (routes/agents.py). Read by
    # `_ae_sync_existing_builtin`'s additive events-channel sync
    # (agent_engine.py): that sync used to unconditionally re-add any
    # default channel missing from the stored row, which silently
    # reverted an operator's deliberate channel removal on the next
    # restart. Once this flag is set, the additive sync stops touching
    # this row's `events` at all — same "operator edit wins" principle
    # `conditions`/`cooldown_minutes` already get, applied to `events`.
    # `server_default='false'` for the same reason `has_explicit_alert`
    # has one.
    events_operator_edited: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default='false')

    # Runtime state. `status` ∈ active / inactive / cooldown / completed.
    # `completed` is the terminal state for lifespan-bounded agents
    # (one_shot, n_fires, until_date). Engine skips `completed` rows
    # entirely; operator can re-arm by editing back to active/inactive.
    status: Mapped[str]          = mapped_column(String(16), nullable=False, default="inactive")
    last_triggered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    trigger_count: Mapped[int]   = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Lifespan — controls whether the agent persists or auto-completes.
    # Industry analogue: TradingView's "once" vs "every time" alerts;
    # IBKR's Active vs Triggered. Lets algos spawn one-shot agents
    # (e.g. an expiry-day auto-close that should only fire once) AND
    # operators keep persistent agents (loss alerts, summaries).
    #
    #   "persistent" : default. Active ↔ Cooldown forever until
    #                  operator deactivates.
    #   "one_shot"   : fires ONCE then completes.
    #   "n_fires"    : fires up to lifespan_max_fires times then
    #                  completes (1 = same as one_shot but more
    #                  explicit; >1 = bounded recurring agent).
    #   "until_date" : completes when now >= lifespan_expires_at.
    #                  Useful for "watch this until expiry" agents
    #                  that algos spawn with a known end date.
    schema_version: Mapped[int]  = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    # 'cycle' agents are evaluated each engine tick; 'event' agents match each new log record.
    kind: Mapped[str]            = mapped_column(String(16), nullable=False, default="cycle", server_default=text("'cycle'"))
    # Version of the seeded definition last written to this row. Seeding only rewrites a
    # row when the code's version is newer.
    #
    # `seed_version` alone does NOT make operator edits survive restarts, despite the
    # comment that used to live here — `update_agent()` (routes/agents.py) never bumps
    # this column, so an operator UI edit to a seeded row leaves it at whatever version
    # it was last seeded at. The NEXT time `SEED_VERSION` increments for any unrelated
    # reason, `seed_action()` sees `row.seed_version < current_version` and silently
    # overwrites the operator's edited `conditions`/`events`/`actions` right back to the
    # hardcoded spec (2026-10 fix). `seed_spec_hash` closes that gap: it's a sha256 of
    # the (conditions, events, actions) this code last ACTUALLY WROTE to this row,
    # recomputed against the row's CURRENT content on the next seed attempt — a mismatch
    # means the row diverged from what seeding wrote (an operator edit happened since),
    # and `seed_action()` skips the overwrite instead of discarding it. NULL for every
    # row seeded before this column existed (and for any non-seeded/operator-authored
    # row) — `seed_action()` treats NULL as "no history to compare against", i.e. safe to
    # update, same as today's pre-fix behavior, so this is purely additive for legacy data.
    seed_version: Mapped[int]    = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    seed_spec_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    # `priority` — 2026-10 routing-tree plan. A channel-agnostic severity
    # token ("critical"/"urgent"/"high"/"medium"/"info"/"low" — same
    # vocabulary as `_TIER_TO_NTFY_PRIORITY`'s keys, but a DISTINCT column
    # from `tier` above) that `backend/api/algo/alert_routing.py`'s
    # resolver matches on to pick a channel set, for a `kind='event'`
    # agent that has NO per-slug override row in that module's routing
    # table (every one of the 20 seeded agents has an explicit per-slug
    # override, so this column is a forward-looking fallback — a future
    # seeded or operator-authored event agent that doesn't get its own
    # override still resolves to a sane generic channel set via its
    # `priority`). Deliberately NOT reused from `tier`: `tier` already
    # drives topic-scoped suppression for threshold/cycle agents and
    # resolves an ntfy *priority value* for several existing renderers
    # (`_rec_tracked_ntfy_priority`/`_TIER_TO_NTFY_PRIORITY`) — conflating
    # the two would silently change already-pinned golden-test behavior
    # for agents like ERROR_AGENT/RICH_ALERT_AGENT (which carry no `tier`
    # override and must resolve `None`, never a tier-derived default, for
    # ntfy priority). Nullable, no default — `None` resolves through the
    # routing module's own generic-tier fallback ladder, never crashes.
    priority: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    lifespan_type: Mapped[str]   = mapped_column(
        String(16), nullable=False, default="persistent"
    )
    lifespan_max_fires: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    lifespan_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # ── Sprint E (Agent/Bracket/Template unification phase) — Brackets
    #    became `Agent(kind='bracket')` rows ──────────────────────────
    #
    # `legacy_template_id` (a UNIQUE FK to `order_templates.id`) and
    # `bracket_config` (the mirrored TP/SL/Wing JSONB payload) are both
    # removed (Bracket/Template-GTT removal, T3.6, 2026-11) along with
    # the `order_templates` table itself — the stale note that used to
    # live here ("order_templates stays the real FK anchor... kept in
    # place, not dropped, per Sprint E's brief") no longer applies now
    # that Bracket is fully gone. Any pre-existing `kind='bracket'`
    # Agent row is left in place by this removal (not deleted), but
    # carries neither column anymore and is no longer kept in sync with
    # anything, since `backend.api.algo.bracket_registry` (the mirror
    # writer) and `template_attach.load_template_for_slug_or_id` (the
    # live order-fill reader) were both deleted in T3.1.

    # ── Alert hierarchy / noise reduction (Sprint 1, May 2026) ─────────
    #
    # tier   — severity bucket. critical / high / medium / low.
    #          Drives topic-scoped suppression: if a higher-tier agent
    #          fires for the same topic, lower-tier agents are logged
    #          as suppressed and skipped (no push notification).
    # topic  — freeform tag. Agents with the same topic are siblings —
    #          one tier wins, others are suppressed. Operator decides
    #          which agents are "about the same thing"; default
    #          'general' means no topic-suppression.
    # digest_window_sec — stored column only (default 30). No dispatch
    #          buffering is implemented against it; every fire is
    #          dispatched immediately. The UI field was removed.
    tier: Mapped[str]            = mapped_column(
        String(16), nullable=False, default="medium",
    )
    topic: Mapped[str]           = mapped_column(
        String(64), nullable=False, default="general",
    )
    digest_window_sec: Mapped[int] = mapped_column(
        Integer, nullable=False, default=30,
    )

    # ── Debounce (Phase 21) — "fire only when condition holds for N
    #    consecutive minutes." Eliminates spike-driven false positives:
    #    a single tick where pnl_pct dips to -2.1% from a Kite quote
    #    glitch no longer trips a 30-min cooldown.
    #
    #    Semantics:
    #      debounce_minutes = 0 (default) — fire immediately on first
    #                          true evaluation. Backwards-compatible.
    #      debounce_minutes = N — record the timestamp of the FIRST
    #                          true evaluation (in condition_first_true_at);
    #                          on subsequent ticks, fire only when
    #                          (now - first_true_at) ≥ N minutes AND
    #                          condition is still true. ANY false
    #                          evaluation resets first_true_at to NULL.
    #
    #    Industry analogue: Datadog `For:`, Grafana `For:`, CloudWatch
    #    `EvaluationPeriods` — universal in production rule engines.
    debounce_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0,
    )
    condition_first_true_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    # ── Phase 22: tagging + quiet hours ─────────────────────────────
    #
    # tags — free-form labels for filtering on /agents. Industry analogue:
    #   Datadog tags, Grafana labels. Empty list = untagged. Operators
    #   can group agents by strategy ("iron-condor", "nifty"), by lifecycle
    #   ("review-q3", "draft"), or anything else. Tags are read on the
    #   /agents page filter chips and via the MCP `list_agents(tag=...)`
    #   path.
    tags: Mapped[list]           = mapped_column(JSONB, nullable=False, default=list)
    # blackout_windows — list of {"start": "HH:MM", "end": "HH:MM"} entries
    #   in IST. When the current wall-clock IST time is INSIDE any window,
    #   the engine skips this agent in run_cycle. Use for "no alerts during
    #   12:00-13:00 lunch" or "muted during scheduled deploy".
    #   Crossing-midnight windows ({"start":"23:00","end":"01:00"}) supported.
    #   Industry analogue: Datadog `mute_until`, PagerDuty maintenance windows,
    #   Grafana silences.
    blackout_windows: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)

    # Meta
    is_system: Mapped[bool]      = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class AgentEvent(Base):
    __tablename__ = "agent_events"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    # Indexed — alerts/agents/logs pages all filter by agent_id; without
    # the index every page load was a seq-scan on a growing append-only
    # table.
    agent_id: Mapped[int]        = mapped_column(
        Integer, ForeignKey("agents.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    event_type: Mapped[str]      = mapped_column(String(32), nullable=False)
    trigger_condition: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # The (sim_mode, agent_id, timestamp DESC) composite index in init_db
    # covers every query that previously used a singleton sim_mode index.
    # index=False here so SQLAlchemy's metadata.create_all (new installs)
    # doesn't also create the now-redundant singleton; the composite is
    # created explicitly in init_db regardless.
    sim_mode: Mapped[bool]       = mapped_column(
        Boolean, nullable=False, default=False, index=False,
    )
    # Indexed — every list query orders by timestamp DESC and most filter
    # by a recent time range.
    timestamp: Mapped[datetime]  = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )


class BrokerConnectionEvent(Base):
    __tablename__ = "broker_connection_events"

    id:         Mapped[int]            = mapped_column(primary_key=True, autoincrement=True)
    account:    Mapped[str]            = mapped_column(String(32), nullable=False, index=True)
    broker_id:  Mapped[str]            = mapped_column(String(32), nullable=False)
    event_type: Mapped[str]            = mapped_column(String(32), nullable=False, index=True)
    event_ts:   Mapped[datetime]       = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    detail:     Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)


class BrokerIssueDaily(Base):
    __tablename__ = "broker_issue_daily"
    __table_args__ = (
        UniqueConstraint("broker_id", "account", "issue_date",
                         name="uq_broker_issue_daily_broker_account_date"),
        Index("ix_broker_issue_daily_date", "issue_date"),
        Index("ix_broker_issue_daily_broker_date", "broker_id", "issue_date"),
    )
    id:          Mapped[int]      = mapped_column(primary_key=True, autoincrement=True)
    broker_id:   Mapped[str]      = mapped_column(String(32), nullable=False)
    account:     Mapped[str]      = mapped_column(String(32), nullable=False)
    issue_date:  Mapped[date]     = mapped_column(Date, nullable=False)
    issue_count: Mapped[int]      = mapped_column(Integer, nullable=False, default=0)
    breakdown:   Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    updated_at:  Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                   nullable=False,
                                                   default=lambda: datetime.now(timezone.utc),
                                                   onupdate=lambda: datetime.now(timezone.utc))


# ---------------------------------------------------------------------------
# Sim iteration — one row per simulator iteration. A single `/start` call
# with `iterations: N` creates N rows, all sharing the same `parent_run_id`
# (the SimIteration row of iteration 1). Stats land in `summary_json` at
# the end of each iteration so reports survive a `/clear` wipe of the
# detailed event/order rows.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Sim recording — deterministic event log for "replay this sim run later".
#
# When the operator runs a sim with record_mode=true, SimDriver buffers
# every state-mutating event (tick, position add/close, GTT lifecycle,
# chase fill, agent fire) with a relative timestamp. On sim stop the
# buffer flushes to one row here. SimReplayDriver consumes the row to
# re-emit the events at configurable speed — the operator's screen
# looks identical to the original run.
#
# Industry analogue: NinjaTrader Market Replay binary, IBKR session log
# replay. Event-stream recording (not input-only) keeps replay
# deterministic regardless of code changes between record + replay.
# ---------------------------------------------------------------------------

class SimRecording(Base):
    __tablename__ = "sim_recordings"

    id: Mapped[int]            = mapped_column(primary_key=True, autoincrement=True)
    # Operator-supplied free-form label ("NIFTY -3% with Default-Bull").
    label: Mapped[str]         = mapped_column(String(160), nullable=False, default="")
    scenario: Mapped[Optional[str]]   = mapped_column(String(64), nullable=True)
    seed_mode: Mapped[Optional[str]]  = mapped_column(String(32), nullable=True)
    # Wall-clock timestamps of the recording window. duration_sec is
    # ended_at - started_at; surfaced as a column so the Replays tab
    # doesn't have to compute it client-side.
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    ended_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    duration_sec: Mapped[float] = mapped_column(Numeric(12, 4), nullable=False, default=0.0)
    tick_count: Mapped[int]    = mapped_column(Integer, nullable=False, default=0)
    event_count: Mapped[int]   = mapped_column(Integer, nullable=False, default=0)
    # Event log — list of {t, kind, payload} dicts. Compact at ~150 KB
    # per ~10-min sim; bounded by SimDriver's tick rate * duration.
    payload: Mapped[dict]      = mapped_column(JSONB, nullable=False, default=dict)
    owner_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class SimIteration(Base):
    __tablename__ = "sim_iterations"

    id: Mapped[int]                = mapped_column(primary_key=True, autoincrement=True)
    slug: Mapped[str]              = mapped_column(String(64), nullable=False, unique=True, index=True)
    # First iteration of a multi-run; iteration 1 references itself.
    parent_run_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("sim_iterations.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    iteration_index: Mapped[int]   = mapped_column(Integer, nullable=False, default=1)
    iterations_total: Mapped[int]  = mapped_column(Integer, nullable=False, default=1)
    regime: Mapped[str]            = mapped_column(String(64), nullable=False)
    seed: Mapped[Optional[int]]    = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime]   = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # 'book_empty' | 'time_limit' | 'scenario_complete' | 'stopped' | 'failed'
    end_reason: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Full start() params as JSON — used by /replay to reconstruct the run
    params_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # End-of-iteration stats: P&L per account, # agent fires, # orders, etc.
    summary_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


# ---------------------------------------------------------------------------
# Market report — single-row cache (id=1). Reused across deploys when <24h old.
# ---------------------------------------------------------------------------

class MarketReport(Base):
    __tablename__ = "market_report"

    id: Mapped[int]            = mapped_column(Integer, primary_key=True)
    content: Mapped[str]       = mapped_column(Text, nullable=False)
    cycle_date: Mapped[str]    = mapped_column(String(32), nullable=False)
    refreshed_at: Mapped[str]  = mapped_column(String(128), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class MarketOutlook(Base):
    """Qualitative month-ahead market outlook/thesis (2026-12) — directional
    bias + named catalysts/risks per asset class, and how current
    holdings/positions would likely be affected. Same id=1 upsert shape as
    MarketReport. Generated once daily by
    `background._perform_outlook_refresh_once`, AFTER that day's
    MarketReport + news have both refreshed (the outlook prompt consumes
    their content as input) — never generated from a live request; the
    `GET /api/market/outlook` route is DB-read-only."""
    __tablename__ = "market_outlook"

    id: Mapped[int]            = mapped_column(Integer, primary_key=True)
    content: Mapped[str]       = mapped_column(Text, nullable=False)
    cycle_date: Mapped[str]    = mapped_column(String(32), nullable=False)
    refreshed_at: Mapped[str]  = mapped_column(String(128), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Agent grammar — the extensible token catalog that defines every condition,
# notify channel, and action available to the Agent engine. Built-in tokens
# are seeded at startup with is_system=True; operators add/tune runtime
# tokens via the admin UI (planned) without restarting.
# ---------------------------------------------------------------------------

class GrammarToken(Base):
    __tablename__ = "grammar_tokens"

    id: Mapped[int]           = mapped_column(primary_key=True, autoincrement=True)

    # Three grammar domains — each has its own token namespace:
    #   'condition' : metric, scope, operator, function
    #   'notify'    : channel, format, template
    #   'action'    : action_type
    grammar_kind: Mapped[str] = mapped_column(String(16),  nullable=False, index=True)
    token_kind: Mapped[str]   = mapped_column(String(32),  nullable=False, index=True)
    token: Mapped[str]        = mapped_column(String(128), nullable=False)

    # Semantic classification of the value the token produces or accepts.
    # 'number' | 'string' | 'boolean' | 'enum' | 'array' | 'object' | 'void'
    value_type: Mapped[Optional[str]] = mapped_column(String(16),  nullable=True)
    # Human-readable unit for numeric metrics: "₹", "%", "₹/min", "%/min", "min", ...
    units: Mapped[Optional[str]]      = mapped_column(String(16),  nullable=True)
    description: Mapped[str]          = mapped_column(Text,        nullable=False, default="")

    # Dispatch pointer. For metric/scope/operator/action_type/function: dotted
    # path to a Python resolver/handler function. For channel/format: dotted
    # path to a class or callable. The engine imports by name at reload time.
    resolver: Mapped[Optional[str]]   = mapped_column(String(256), nullable=True)

    # Structured schema describing expected params — used by the admin UI to
    # render forms and by the runtime to validate. Shape:
    #   {"param_name": {"type": "number|string|enum|...", "required": true,
    #                    "enum": [...], "default": ..., "token_ref_ok": true}}
    params_schema: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # For enum value_types: list of legal string values.
    enum_values: Mapped[Optional[list]]   = mapped_column(JSONB, nullable=True)
    # For notify template tokens: the template body with ${placeholder} syntax.
    template_body: Mapped[Optional[str]]  = mapped_column(Text, nullable=True)

    # System tokens ship with the code and are regenerated from seeds each boot.
    # Operators cannot delete them; they can only deactivate. Custom tokens have
    # is_system=False and are freely editable/deletable via the admin UI.
    is_system: Mapped[bool]   = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool]   = mapped_column(Boolean, nullable=False, default=True)
    # Where a token's data lives, e.g. {"table": "log_events", "column": "tags", "match": "contains"}.
    source: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint('grammar_kind', 'token_kind', 'token',
                         name='uq_grammar_token'),
    )


# ---------------------------------------------------------------------------
# Settings — DB-backed tunables. Previously lived in backend_config.yaml;
# moved here so operators can tweak thresholds, cadences, and capability
# flags from /admin/settings without a deploy. Seeded on first boot from
# YAML defaults (see backend/api/algo/settings_seed.py).
# ---------------------------------------------------------------------------

class Setting(Base):
    __tablename__ = "settings"

    id: Mapped[int]           = mapped_column(primary_key=True, autoincrement=True)
    # Bucket name shown as a section heading on /admin/settings. Seeded
    # buckets: alerts / performance / simulator / notifications / logging.
    category: Mapped[str]     = mapped_column(String(32), nullable=False, index=True)
    # Dotted path key, unique across all categories.
    key: Mapped[str]          = mapped_column(String(128), unique=True, nullable=False, index=True)
    # Value type discriminator: 'int' | 'float' | 'bool' | 'string' | 'enum'.
    value_type: Mapped[str]   = mapped_column(String(16), nullable=False)
    # Serialised value string — always text; parsers handle coercion.
    value: Mapped[str]        = mapped_column(Text, nullable=False, default="")
    # Default shipped with the code; used when "Reset" is pressed.
    default_value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # One-line human description rendered in the UI.
    description: Mapped[str]  = mapped_column(Text, nullable=False, default="")
    # For enum: {"enum": ["..."]}. For numeric: {"min": ..., "max": ..., "step": ...}.
    schema: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # Units shown after the value in the UI: '₹', '%', 'min', '₹/min', etc.
    units: Mapped[Optional[str]]   = mapped_column(String(16), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Agent templates — RETIRED (Sprint D2, Agent/Bracket/Template unification
# phase, 2026-10). The `AgentTemplate` model / `agent_fragments` table that
# used to live here were fully migrated into `Agent` rows with
# `kind='template'` (see `Agent` below, and
# `backend/api/algo/template_registry.py`'s `migrate_and_retire_agent_
# fragments()` for the one-time backfill-then-drop migration). A saved
# condition/notify sub-tree is now just an ordinary `Agent` row, referenced
# inline via `{"$ref": "<slug>"}` exactly as before — only the storage
# changed, not the `$ref` mechanism itself.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# `OrderTemplate` (the `order_templates` table) removed in full (Bracket/
# Template-GTT removal, T3.6, 2026-11, the final sub-sprint of a 6-part
# removal — see T3.1-T3.5 for everything that stopped reading/writing it
# first). It used to carry the TP/SL/Wing exit-rule presets the operator
# picked at OrderTicket submit time; that whole template-attach pipeline
# (`backend/api/algo/template_attach.py`) was deleted in T3.1. The table
# and the 6 `AlgoOrder`/`Agent` columns that pointed at or mirrored it are
# dropped via the idempotent `_migrate_drop_order_templates_and_bracket_
# columns` migration (`database.py`).
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# News headlines — accumulated throughout the day, truncated at 07:00 IST
# ---------------------------------------------------------------------------

class NewsHeadline(Base):
    __tablename__ = "news_headlines"

    link: Mapped[str]          = mapped_column(Text, primary_key=True)
    title: Mapped[str]         = mapped_column(Text, nullable=False)
    source: Mapped[str]        = mapped_column(String(128), nullable=False, default="")
    timestamp_display: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Broker accounts — DB-backed credentials with at-rest encryption.
# secrets.yaml seeds this table on first run; subsequent CRUD edits go
# through the /admin/brokers UI and the Connections singleton reloads
# from here without a service restart.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Daily book — per-account, per-symbol end-of-day snapshot for P&L tracking
# ---------------------------------------------------------------------------

class DailyBook(Base):
    """Per-account, per-symbol daily snapshot — feeds the P&L
    date-range page. One row per (date, account, kind, symbol)."""
    __tablename__ = "daily_book"

    id: Mapped[int]            = mapped_column(primary_key=True, autoincrement=True)
    date: Mapped[datetime]     = mapped_column(Date, nullable=False, index=True)
    account: Mapped[str]       = mapped_column(String(32), nullable=False, index=True)
    segment: Mapped[str]       = mapped_column(String(16), nullable=False)   # 'equity' | 'commodity' | 'currency' | 'derivatives'
    kind: Mapped[str]          = mapped_column(String(16), nullable=False)   # 'holdings' | 'positions' | 'trades'
    symbol: Mapped[str]        = mapped_column(String(64), nullable=False)
    exchange: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    qty: Mapped[int]           = mapped_column(Integer, nullable=False, default=0)
    lots: Mapped[int]          = mapped_column(Integer, nullable=False, default=1)
    lot_size: Mapped[int]      = mapped_column(Integer, nullable=False, default=1)
    avg_cost: Mapped[Optional[float]] = mapped_column(Numeric(16, 4), nullable=True)
    ltp: Mapped[Optional[float]]      = mapped_column(Numeric(16, 4), nullable=True)
    day_pnl: Mapped[Optional[float]]  = mapped_column(Numeric(16, 4), nullable=True)
    total_pnl: Mapped[Optional[float]] = mapped_column(Numeric(16, 4), nullable=True)
    # Frozen first-write per (date, account, kind, symbol). Captures
    # the prior-session settlement LTP at the first snapshot of each
    # trading day. COALESCE in the UPSERT ensures subsequent writes never
    # overwrite a non-NULL value. Used by _positions_snapshot() to supply
    # a correct prev_close during closed-hours reads instead of LTP.
    prev_close: Mapped[Optional[float]] = mapped_column(Numeric(16, 4), nullable=True)
    prev_close_backup: Mapped[Optional[float]] = mapped_column(Numeric(16, 4), nullable=True)
    payload_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # raw row for forensics
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    __table_args__ = (
        # One snapshot per symbol per day per account per kind. Re-running
        # the snapshot updates the row instead of duplicating.
        UniqueConstraint("date", "account", "kind", "symbol", name="uq_daily_book_day_acct_kind_sym"),
        # Sprint F (post-audit) — `_override_stale_close_from_snapshot`
        # (Sprint D) runs on every `/api/positions/` cache miss and
        # executes a `DISTINCT ON (account, symbol) ... ORDER BY
        # account, symbol, captured_at DESC` over kind='positions'.
        # With ~100 positions × multiple accounts that's a real query.
        # Composite supports the DISTINCT ON sort.
        Index(
            "ix_daily_book_kind_acct_sym_captured",
            "kind", "account", "symbol", "captured_at",
        ),
    )


class AdminEmailEvent(Base):
    """Audit row for admin/designated outbound emails to partners.
    One row per /api/admin/email-partners POST — captures who sent
    what to whom, when, and how many deliveries succeeded."""
    __tablename__ = "admin_email_events"

    id:               Mapped[int]      = mapped_column(primary_key=True, autoincrement=True)
    created_at:       Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,   # backs admin.py ORDER BY created_at DESC (slice T-8b)
    )
    actor_username:   Mapped[str]      = mapped_column(String(64), nullable=False, index=True)
    actor_role:       Mapped[str]      = mapped_column(String(32), nullable=False)
    # JSON array of usernames actually sent to (post-resolution of presets).
    recipients:       Mapped[list]     = mapped_column(JSONB, nullable=False, default=list)
    subject:          Mapped[str]      = mapped_column(String(256), nullable=False)
    # First 500 chars of body — full body NOT persisted to bound PII risk + DB size.
    body_preview:     Mapped[str]      = mapped_column(Text, nullable=False, default="")
    sent_count:       Mapped[int]      = mapped_column(Integer, nullable=False, default=0)
    failed_count:     Mapped[int]      = mapped_column(Integer, nullable=False, default=0)
    # First 200 chars of per-recipient failure notes; empty when all sent.
    failures_summary: Mapped[str]      = mapped_column(Text, nullable=False, default="")


class BrokerAccount(Base):
    __tablename__ = "broker_accounts"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    # Account code (e.g. "ZG0790") — keep unique so the code paths that
    # already key on this string keep working without a per-row id rewrite.
    account: Mapped[str]         = mapped_column(String(32), unique=True, nullable=False)
    # Canonical vendor identifier. Matches the key in registry._ADAPTERS.
    # Values: "zerodha_kite" (canonical), "kite" (legacy YAML-seeded alias).
    # Future values: "upstox", "angel_one", "dhan", "fyers" etc.
    # Column width 32 to accommodate future multi-word identifiers.
    broker_id: Mapped[str]       = mapped_column(String(32), nullable=False, default="zerodha_kite")
    # api_key is plaintext — Kite API keys aren't a credentialing secret
    # (they pair with api_secret to authenticate, but the key alone leaks
    # nothing). Keeping it in the clear means it shows up unmasked in
    # admin UI lists, which is what operators expect.
    # Type TEXT (not VARCHAR(64)) because some vendors use long JWTs
    # as the api_key value — Groww in particular: their api_key is a
    # ~900-char JWT used as the Bearer header for the access-token mint
    # endpoint, not a short ID like Kite's. Kept TEXT to accommodate
    # any future vendor that does the same.
    api_key: Mapped[str]         = mapped_column(Text, nullable=False)
    # Fernet-encrypted; key derived from cookie_secret via HKDF.
    api_secret_enc: Mapped[str]  = mapped_column(Text, nullable=False)
    password_enc: Mapped[str]    = mapped_column(Text, nullable=False)
    totp_token_enc: Mapped[str]  = mapped_column(Text, nullable=False)
    # IPv6 source binding (Kite enforces one IP per app). Optional —
    # accounts without this fall back to the OS default route.
    source_ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    is_active: Mapped[bool]      = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # ── Multi-broker fields (Sprint 2 prep, May 2026) ─────────────────
    # client_id — for brokers that authenticate by client_id + permanent
    #             access_token (Dhan-style) rather than the api_key /
    #             api_secret / TOTP flow Kite uses. Plaintext, like
    #             api_key (the client_id alone doesn't authenticate).
    # access_token_enc — Fernet-encrypted long-lived access token for
    #             Dhan-style brokers. Operators paste the token from
    #             the broker dashboard; we encrypt at rest and the
    #             adapter reads it during Connections.rebuild_from_db.
    # priority — fallback ordering for PriceBroker market-data calls.
    #            Lower = tried first. Lets the operator tune "if Kite
    #            rate-limits, hit Dhan next" without code changes.
    # extra_config — free-form JSON for per-broker tuning knobs
    #            (rate-limit overrides, custom endpoints, future
    #            adapter settings). Adapters read what they need;
    #            unknown keys are ignored.
    client_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    access_token_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    priority: Mapped[int]            = mapped_column(Integer, nullable=False, default=100)
    extra_config: Mapped[dict]       = mapped_column(JSONB, nullable=False, default=dict)
    # When True (default), this account is eligible for /api/options/historical
    # fallback. The historical endpoint walks the ordered list returned by
    # get_historical_brokers(); accounts with this flag False are skipped so
    # operators can reserve low-rate-limit accounts for order-flow only.
    historical_data_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False, server_default="true"
    )
    # ── Per-account poll priority (Dhan-only, Jul 2026) ───────────────────
    # poll_priority — controls how often the background 30s poller
    #   re-fetches positions/holdings/margins for THIS account.
    #   hot (default) = every 30s, warm = every 120s, cold = every 600s.
    #   Kite + Groww accounts ignore this field; it gates ONLY the Dhan
    #   background poll path.  Values: 'hot' | 'warm' | 'cold'.
    # auto_downgrade_enabled — when True the breaker-open history watcher
    #   will automatically drop this account to 'cold' after ≥5 breaker
    #   opens within a 15-min window.
    # auto_downgraded_at — epoch when the last auto-downgrade fired;
    #   NULL means the current poll_priority was set manually.
    # auto_downgrade_reason — human-readable cause string stamped at
    #   auto-downgrade time, e.g. "5 breaker opens in 15 min".
    poll_priority: Mapped[str] = mapped_column(
        String(8), nullable=False, default="hot", server_default="hot"
    )
    auto_downgrade_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    auto_downgraded_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    auto_downgrade_reason: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True
    )
    # ── Per-account circuit breaker opt-in (Jul 2026) ────────────────────
    # circuit_breaker_enabled — when True, the 3-fail / 5-min open-circuit
    #   breaker is fully active for this account.  When False (the default)
    #   the account still gets its last_ok_at / last_fail_at health stamps
    #   for the admin badge but the OPEN / HALF-OPEN state machine is
    #   bypassed so transient blips on one account never freeze the others.
    #   Currently opt-in only for DH6847; all other accounts stay at False
    #   unless the operator explicitly toggles via PATCH /api/admin/brokers/{id}.
    circuit_breaker_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # ── Display ordering (Jul 2026) ───────────────────────────────────────
    # display_order — canonical position for UI surfaces: dropdowns,
    #   health-badge chip popup, PerformancePage rows, dashboard tables,
    #   order-ticket pickers. Lower = shown earlier.
    #   Seeded at startup via _ensure_shared_broker_schema() one-shot
    #   migration (settings marker 'migrations.display_order_seeded_v1').
    #   Operator can adjust live via PATCH /api/admin/brokers/{id}.
    #   Default 500 so new/unknown accounts land in the middle, not last.
    display_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=500, server_default="500"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Research threads — chat transcripts persisted from MCP sessions on
# /admin/research. One row per "Research RELIANCE" session; the
# `transcript` JSONB carries the back-and-forth + tool calls so the
# operator can revisit the reasoning that led to a thesis. `draft_agent_id`
# links to the Agent row generated by the Drafts tab (NULL until promoted).
# ---------------------------------------------------------------------------

class AuditLog(Base):
    """Single forensic trail for every mutating HTTP request handled
    by the RamboQuant API. Lives alongside `mcp_audit` (which is
    MCP-specific) — together they cover both UI and LLM-initiated
    actions with a uniform shape.

    Populated by `AuditMiddleware` (backend/api/audit.py) on every
    successful 2xx POST / PATCH / PUT / DELETE response. Reads
    (GET) are intentionally NOT audited — the volume would dominate
    storage with no forensic value (a SEBI auditor wants to know
    WHAT CHANGED, not who looked at what).

    Schema is denormalised on purpose: actor_username + actor_role
    are SNAPSHOTTED at request time so a later role demotion doesn't
    rewrite history. `target_type` / `target_id` are best-effort
    structured fields (action middleware can fill them when the
    route's path parameter happens to be the target id); when
    absent the path itself is the only forensic identifier and
    that's fine for v1.

    `request_id` is a UUID injected by the middleware and surfaced
    in response headers + error logs so an audit row can be
    cross-referenced with the API log file for the full request
    trace.

    Industry analogue: SEBI Cat-III audit requirement (8-year
    retention); Bloomberg AIM action_log; Splunk UBA event stream.
    """
    __tablename__ = "audit_log"

    id: Mapped[int]               = mapped_column(primary_key=True, autoincrement=True)
    # Actor snapshot — captured at request time, never rewritten.
    actor_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    actor_username: Mapped[str]   = mapped_column(String(64), nullable=False, default="", index=True)
    actor_role:     Mapped[str]   = mapped_column(String(32), nullable=False, default="")
    # Action descriptor — derived from method + path. e.g. "POST /api/orders/ticket".
    # index=True (btree) removed — btree cannot serve leading-wildcard ilike
    # queries (ilike "%X%"). A GIN trigram index is created in init_db instead
    # when the pg_trgm extension is available; without it queries fall back to
    # seq-scan (correct result, no crash). See S7 migration block in database.py.
    action: Mapped[str]           = mapped_column(String(120), nullable=False)
    # Coarse category tag for filtering. Examples:
    #   'http'             — generic mutating HTTP request (middleware default)
    #   'order.place'      — order placement
    #   'order.fill'       — broker postback fill detail
    #   'order.modify'     — order modification
    #   'order.cancel'     — order cancellation
    #   'agent.action'     — agent engine fired an action
    #   'system.nav'       — NAV compute (background task)
    #   'system.statement' — monthly statement send (background task)
    #   'system.bootstrap' — auto-bootstrap synthetic event
    # Nullable for back-compat with rows written before the column
    # existed. Code paths writing new rows MUST set a category.
    category: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    method: Mapped[str]           = mapped_column(String(8),   nullable=False)
    # index=True removed in slice T-8e — no WHERE clause uses path as a
    # filter; the column was only accessed in ORDER BY / display, making
    # the btree index pure write amplification on a high-volume table.
    # DROP INDEX IF EXISTS ix_audit_log_path is in init_db (slice T block).
    path:   Mapped[str]           = mapped_column(String(255), nullable=False)
    # Optional structured target — captured when the path includes a
    # `/{target_id}` parameter and the middleware can identify the
    # target type from the path prefix. Best-effort; absent for
    # routes that don't follow the convention.
    target_type: Mapped[Optional[str]] = mapped_column(String(40), nullable=True, index=True)
    target_id:   Mapped[Optional[str]] = mapped_column(String(80), nullable=True, index=True)
    # Outcome — HTTP status + optional summary (first 200 chars of
    # response body for JSON responses with a `detail` field).
    status_code: Mapped[int]      = mapped_column(Integer, nullable=False, index=True)
    summary:     Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Request correlation — UUID generated by middleware, mirrored in
    # response headers (`X-Request-ID`) so an operator can trace a
    # specific audit row back to the API log file.
    request_id:  Mapped[str]      = mapped_column(String(36), nullable=False, index=True)
    # Source attribution — IP for forensic reach. Stored unmasked so a
    # SEBI auditor can correlate by client.
    client_ip:   Mapped[Optional[str]] = mapped_column(String(45), nullable=True)
    user_agent:  Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # When the row was written. Indexed for date-range queries (the
    # primary audit UI is "what happened in the last N days").
    created_at:  Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc), index=True,
    )

    __table_args__ = (
        # Composite for the common "actor's activity in a date range" query.
        Index("ix_audit_actor_date", "actor_user_id", "created_at"),
        Index("ix_audit_target",     "target_type",   "target_id"),
    )


class McpAudit(Base):
    """One row per MCP-initiated mutating call (Phase 3 place_order etc.).
    Captures who called what, with what args (redacted of any token
    material), and what happened. Read-only forensic trail — the
    MCP page's Audit tab will surface this in Phase 3+.

    Args are stored as JSONB so we can index into them for forensic
    queries (e.g. "every place_order in the last 24h for ZG0790")
    without parsing strings.
    """
    __tablename__ = "mcp_audit"

    id: Mapped[int]               = mapped_column(primary_key=True, autoincrement=True)
    tool: Mapped[str]             = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    args_redacted: Mapped[dict]   = mapped_column(JSONB, nullable=False, default=dict)
    result_status: Mapped[str]    = mapped_column(String(16), nullable=False, default="ok")
    result_summary: Mapped[str]   = mapped_column(Text, nullable=False, default="")
    request_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc), index=True,
    )


# ---------------------------------------------------------------------------
# Visitor log — one row per unique (ip, UTC-date). Updated in-place when
# the same IP is seen again on the same day.  Populated nightly by
# backend/scripts/visitor_report.py after parsing /var/log/nginx/access.log.
# ---------------------------------------------------------------------------

class VisitorLog(Base):
    """One row per unique (ip, UTC-date). Updated in place if the IP is
    seen again on the same day."""
    __tablename__ = "visitor_log"

    id:            Mapped[int]            = mapped_column(primary_key=True, autoincrement=True)
    ip:            Mapped[str]            = mapped_column(String(45), nullable=False)               # IPv4 or IPv6
    seen_date:     Mapped[datetime]       = mapped_column(Date, nullable=False)                      # UTC date
    country:       Mapped[Optional[str]]  = mapped_column(String(2),   nullable=True)                # ISO-2 e.g. "IN"
    region:        Mapped[Optional[str]]  = mapped_column(String(8),   nullable=True)                # ISO subdivision e.g. "KA"
    city:          Mapped[Optional[str]]  = mapped_column(String(80),  nullable=True)
    asn:           Mapped[Optional[str]]  = mapped_column(String(32),  nullable=True)                # "AS9498" style
    request_count: Mapped[int]            = mapped_column(Integer, nullable=False, default=0)
    first_seen_at: Mapped[datetime]       = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at:  Mapped[datetime]       = mapped_column(DateTime(timezone=True), nullable=False)
    last_path:     Mapped[Optional[str]]  = mapped_column(String(200), nullable=True)
    user_agent:    Mapped[Optional[str]]  = mapped_column(String(400), nullable=True)
    created_at:    Mapped[datetime]       = mapped_column(
        DateTime(timezone=True), nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        Index("ix_visitor_log_ip_date",   "ip", "seen_date", unique=True),
        Index("ix_visitor_log_seen_date", "seen_date"),
    )


class ResearchThread(Base):
    __tablename__ = "research_threads"

    id: Mapped[int]               = mapped_column(primary_key=True, autoincrement=True)
    symbol: Mapped[str]           = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str]            = mapped_column(String(256), nullable=False, default="")
    thesis_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    confidence: Mapped[str]       = mapped_column(String(16), nullable=False, default="unsure")  # bull / bear / neutral / unsure
    transcript: Mapped[list]      = mapped_column(JSONB, nullable=False, default=list)
    draft_agent_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("agents.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    created_by_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class HedgeProxy(Base):
    """Pair-only cross-reference between a HELD instrument
    (`proxy_symbol`) and an UNDERLYING root (`target_root`) it can hedge
    against. Conversion factor is ALWAYS derived dynamically at runtime
    from current LTPs (`factor = proxy_LTP / target_spot`); lot count
    comes from `effective_qty / target_lot_size` via the instruments
    cache. No tuning knobs to maintain.

    Operator: "to start with table can have goldm and gold, with
    goldbees cross reference, similarly silverm, silver and silverbees.
    the conversion is dynamic, the code should find it based units and
    market value and convert into option lots and qty."

    Schema simplified 2026-06-17 — the earlier Stage 2 shape with
    conversion_kind / static_factor / beta / correlation / kind /
    source columns was over-engineered for ETF tracking hedges (all
    conversions are dynamic, all correlations ~1.0 by construction).
    A one-time migration in `seed_hedge_proxies` DROPs the legacy
    table on next boot so the new schema lands cleanly.
    """
    __tablename__ = "hedge_proxies"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    proxy_symbol: Mapped[str]    = mapped_column(String(32), nullable=False, index=True)
    target_root: Mapped[str]     = mapped_column(String(32), nullable=False, index=True)
    is_active: Mapped[bool]      = mapped_column(Boolean, nullable=False, default=True)
    note: Mapped[Optional[str]]  = mapped_column(Text, nullable=True)
    # Stage 3 placeholder. For ETF tracking hedges (Stage 2, current
    # use case) this is always 1.0 — GOLDBEES → GOLD correlation is
    # ~1.0 by construction (the ETF's NAV mechanics force it). Reserved
    # for future stock-vs-index hedges (RELIANCE → NIFTY etc.) where
    # the value WOULD be auto-generated from a rolling regression of
    # daily returns (R² between proxy and target). Column exists so
    # the schema doesn't need a migration when Stage 3 lands.
    correlation: Mapped[float]   = mapped_column(Numeric(6, 4), nullable=False, default=1.0,
                                                  server_default="1.0")
    # Stage 3 — regression slope from a rolling regression of proxy
    # daily returns vs target daily returns (`proxy_return = α + β ×
    # target_return + ε`). NULL → Stage 2 ETF case where β=1.0 by
    # construction. Populated by POST /api/admin/hedge-proxies/{id}/compute
    # on demand (Stage 3) and by a periodic background task (Stage 4).
    beta: Mapped[Optional[float]] = mapped_column(Numeric(10, 4), nullable=True)
    regression_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    # Sprint D — surfaces a failed regression run so the operator
    # can distinguish "computed 3 days ago OK" from "tried 3 days
    # ago, failed, won't retry until <max_age_days> elapses". Pre-fix
    # the daily background task wrote `regression_at = now()` even on
    # failure, so the freshness gate blocked retries silently for a
    # week. Schema: nullable string holding the last failure reason
    # (`"too few overlapping bars"`, `"symbol resolution failed"`,
    # `"broker timeout"`, ...); NULL means the last run succeeded.
    regression_error: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True,
    )
    # Annualised volatility (σ × √252) of the daily-return series used
    # for the regression. NULL until the regression has run successfully.
    # `target_sigma` is the one the operator typically reads (it tells
    # them how volatile the hedged underlying is); `proxy_sigma` is the
    # ETF / stock proxy's own vol, useful for sanity-checking
    # leveraged-ETF cases where β should be ~2-3 × the target's vol.
    target_sigma: Mapped[Optional[float]] = mapped_column(Numeric(10, 4), nullable=True)
    proxy_sigma:  Mapped[Optional[float]] = mapped_column(Numeric(10, 4), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint("proxy_symbol", "target_root", name="uq_hedge_proxy_pair"),
    )


class CodeMetricsSnapshot(Base):
    """Per-release codebase-health snapshot. Captured by
    `scripts/capture_metrics.py` either manually or from the deploy
    pipeline so the operator can watch eight cross-cutting health
    metrics trend across releases.

    Eight metrics — six numeric backend/frontend pairs plus bug_count
    and per_page_latency_ms — populated from radon, vulture, jscpd,
    pytest-cov, ESLint, the e2e perf spec, and `git log` heuristics.
    See `scripts/capture_metrics.py` for the exact tool→column wiring.

    Phase 1 deliberately omits decoupling (afferent/efferent coupling
    requires an import-graph build via pydeps or a custom AST walker —
    deferred to Phase 2). The `notes` column is the operator-facing
    free-text channel; `raw_payload` keeps the full tool stdout JSON
    for forensics ("why did duplicated_lines spike on v2.4?").

    Idempotency: `release_tag` is UNIQUE — the capture script logs +
    skips when a row for the same tag already exists unless `--force`
    is passed (the force path UPDATEs in place rather than INSERTing
    a second row, so the trend chart stays clean).
    """
    __tablename__ = "code_metrics_snapshots"

    id: Mapped[int]               = mapped_column(primary_key=True, autoincrement=True)
    # Release identifier. Usually `git describe --tags --abbrev=0`
    # (e.g. 'v2.1.0'); operator-triggered captures use
    # 'manual-YYYY-MM-DD'; dev-branch captures use 'dev-<short-sha>'.
    release_tag: Mapped[str]      = mapped_column(String(64), unique=True, nullable=False, index=True)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc), index=True,
    )
    # Commit hash captured at run time. Useful for reproducing a
    # snapshot (`git checkout <git_sha>` then re-run capture).
    git_sha: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)

    # ── Backend metrics (Python — radon + vulture + pytest-cov) ────
    backend_loc:               Mapped[Optional[int]]   = mapped_column(Integer, nullable=True)
    backend_complexity_avg:    Mapped[Optional[float]] = mapped_column(Numeric(8, 4),  nullable=True)
    backend_complexity_max:    Mapped[Optional[int]]   = mapped_column(Integer, nullable=True)
    backend_duplicated_lines:  Mapped[Optional[int]]   = mapped_column(Integer, nullable=True)
    backend_stale_count:       Mapped[Optional[int]]   = mapped_column(Integer, nullable=True)
    backend_coverage_pct:      Mapped[Optional[float]] = mapped_column(Numeric(6, 4),  nullable=True)

    # ── Frontend metrics (JS/Svelte — jscpd + ESLint + wc) ─────────
    frontend_loc:              Mapped[Optional[int]]   = mapped_column(Integer, nullable=True)
    frontend_complexity_avg:   Mapped[Optional[float]] = mapped_column(Numeric(8, 4),  nullable=True)
    frontend_complexity_max:   Mapped[Optional[int]]   = mapped_column(Integer, nullable=True)
    frontend_duplicated_lines: Mapped[Optional[int]]   = mapped_column(Integer, nullable=True)
    frontend_stale_count:      Mapped[Optional[int]]   = mapped_column(Integer, nullable=True)
    frontend_coverage_pct:     Mapped[Optional[float]] = mapped_column(Numeric(6, 4),  nullable=True)

    # ── Cross-cutting ───────────────────────────────────────────────
    # Count of commits matching the bug-fix heuristic between the
    # previous release tag and this one (or the last 30 days for
    # 'manual-*'). See `_count_bug_commits` in capture script.
    bug_count_since_last_release: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Per-page latency dict: { "/pulse": {dcl: 221, idle: 4223, lcp: 2012}, ... }
    # JSONB so the schema doesn't churn when pages come and go. Empty
    # dict `{}` when the e2e spec hasn't been run yet (capture script
    # logs a warning + writes {}).
    per_page_latency_ms: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)

    # Test execution times. Populated when --with-test-times is passed to
    # the capture script (requires pytest-json-report for backend;
    # Playwright JSON reporter for frontend). Structure:
    # {
    #   "backend":  { "total_tests": N, "total_wall_time_s": F,
    #                 "median_s": F, "max_s": F,
    #                 "top_10_slowest": [{"name": "...", "duration_s": F}, ...],
    #                 "slow_count": N, "slow_threshold_s": 1.0 },
    #   "frontend": { same shape or {"_skipped": "..."} }
    # }
    # NULL when not yet captured (first snapshot, or capture run without
    # --with-test-times). {} when the flag was passed but the JSON output
    # was not found.
    test_response_times: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)

    # Operator-facing free-text channel for release notes / context.
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Full tool outputs (radon json, vulture text, jscpd report,
    # coverage json fragments). Saved for forensics — never queried
    # by routes. Capped at ~1MB by truncating each tool's payload
    # in the capture script.
    raw_payload: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)


class PerfSnapshot(Base):
    """Per-page / per-route static + runtime perf metrics snapshot.

    Captured nightly at 04:00 IST by ``_task_perf_snapshot`` in
    ``background.py`` (runs ``scripts/perf_baseline.py``). One row per
    ``(side, page_or_route)`` per run — the writer inserts a fresh row
    on every cron tick; retention is 365 days (configurable via
    ``retention.perf_snapshots_days`` in settings).

    Frontend rows carry ``lcp_ms / tbt_ms / heap_mb`` when the optional
    ``--with-runtime`` Playwright pass succeeds; backend rows leave these
    NULL. Backend rows carry ``route_p50_ms / route_p95_ms / route_qps``
    when available (future load-test integration); frontend rows leave
    them NULL.

    ``hotspots_json`` stores the top-5 cyclomatic-complexity hotspots as
    ``[{fn_name, cc, line}]`` — the raw list from radon / Svelte heuristic.
    """
    __tablename__ = "perf_snapshots"
    __table_args__ = (
        Index("ix_perf_snapshots_page_captured", "page_or_route", "captured_at"),
        Index("ix_perf_snapshots_captured_at", "captured_at"),
    )

    id: Mapped[int]             = mapped_column(primary_key=True, autoincrement=True)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    commit_sha: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    # 'FE' = frontend page / lib component; 'BE' = backend route controller
    side: Mapped[str]           = mapped_column(String(2), nullable=False)
    # '/pulse' | 'lib::MarketPulse' | 'GET /api/quote'
    page_or_route: Mapped[str]  = mapped_column(String(160), nullable=False)

    # ── Static complexity metrics ────────────────────────────────────
    loc: Mapped[Optional[int]]          = mapped_column(Integer, nullable=True)
    effect_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    state_count: Mapped[Optional[int]]  = mapped_column(Integer, nullable=True)
    derived_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    cc_max: Mapped[Optional[int]]       = mapped_column(Integer, nullable=True)
    cc_avg: Mapped[Optional[float]]     = mapped_column(Numeric(8, 4),  nullable=True)
    hotspots_json: Mapped[Optional[dict]] = mapped_column(JSONB,  nullable=True)

    # ── Frontend runtime (Playwright — only when --with-runtime ran) ─
    lcp_ms: Mapped[Optional[int]]   = mapped_column(Integer, nullable=True)
    tbt_ms: Mapped[Optional[int]]   = mapped_column(Integer, nullable=True)
    heap_mb: Mapped[Optional[float]] = mapped_column(Numeric(10, 4), nullable=True)

    # ── Backend runtime (load-test integration — future) ────────────
    route_p50_ms: Mapped[Optional[int]]  = mapped_column(Integer, nullable=True)
    route_p95_ms: Mapped[Optional[int]]  = mapped_column(Integer, nullable=True)
    route_qps: Mapped[Optional[float]]   = mapped_column(Numeric(10, 4), nullable=True)


class MoversSnapshot(Base):
    """Last-good winners/losers snapshot for off-hours display.

    Written at the end of every successful in-market movers fetch.
    One row per IST calendar date (upserted — the latest intraday
    call always wins for that date). The route reads the most recent
    row when the market is closed and the live broker call would return
    an empty result.

    Retention: 7 days (purged daily by _task_purge_persistence_caches).
    """
    __tablename__ = "movers_snapshots"

    id:           Mapped[int]      = mapped_column(primary_key=True, autoincrement=True)
    date:         Mapped[datetime] = mapped_column(Date, nullable=False, index=True)
    # JSON-serialised list[dict] — each dict is one MoverRow payload.
    payload_json: Mapped[str]      = mapped_column(Text, nullable=False)
    captured_at:  Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        # One row per date — upsert path replaces on conflict.
        UniqueConstraint("date", name="uq_movers_snapshots_date"),
    )


class OrderBookSnapshot(Base):
    """Last-good broker order-book / GTT-list snapshot, for closed-hours
    display (2026-10-30, same "staleness freeze" convention as
    `MoversSnapshot` above and `daily_book` for positions/holdings).

    Written at the end of every successful in-market `/api/orders` or
    `/api/orders/gtts` broker fetch. One row per (kind, date) — upserted,
    the latest intraday call always wins. The route reads the most
    recent row for that `kind` when the market is closed, instead of
    making a doomed broker call (the day's access_token often isn't
    refreshed yet before 08:00 IST) — operator: "it should show the
    stored order info without checking with brokers during market
    close hours."

    Retention: not yet wired into `_task_purge_persistence_caches` —
    7-day purge (MoversSnapshot's own retention) is a reasonable
    follow-up, not required for correctness (an unbounded but tiny
    one-row-per-day-per-kind table).
    """
    __tablename__ = "order_book_snapshots"

    id:           Mapped[int]      = mapped_column(primary_key=True, autoincrement=True)
    kind:         Mapped[str]      = mapped_column(String(16), nullable=False, index=True)  # 'orders' | 'gtts'
    date:         Mapped[datetime] = mapped_column(Date, nullable=False, index=True)
    # JSON-serialised list[dict] — each dict is one OrderRow/GttRow payload.
    payload_json: Mapped[str]      = mapped_column(Text, nullable=False)
    captured_at:  Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint("kind", "date", name="uq_order_book_snapshots_kind_date"),
    )


class MarketLifecycleEvent(Base):
    """Audit row for every per-exchange lifecycle transition fired by
    `backend.api.algo.market_lifecycle.MarketLifecycle.poll()`.

    One row per (exchange, event_type) transition. Retention is short
    (~30 days) — the table is informational only, and a missing row
    does not affect lifecycle dispatch. Used by /admin to surface
    "which handlers fired this morning at NSE open" + by debug tooling
    to spot handlers that consistently error.
    """
    __tablename__ = "market_lifecycle_events"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    exchange: Mapped[str]        = mapped_column(String(8), nullable=False)
    event_type: Mapped[str]      = mapped_column(String(20), nullable=False)
    fired_at: Mapped[datetime]   = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    is_holiday: Mapped[bool]     = mapped_column(Boolean, nullable=False, default=False)
    handlers_run: Mapped[int]    = mapped_column(Integer, nullable=False, default=0)
    handlers_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    __table_args__ = (
        Index("ix_lifecycle_fired_at", "fired_at"),
        Index("ix_lifecycle_exch_type_fired", "exchange", "event_type", "fired_at"),
    )


class MarketHoliday(Base):
    """Trading-holiday calendar per exchange, persisted for durable lookup.

    Populated by the daily `_task_holiday_refresh` cron (05:30 IST by default) which
    calls `fetch_holidays(exchange)` — that in turn hits the NSE public API
    (`nseindia.com/api/holiday-master?type=trading`) and normalises the
    payload into (exchange, date) rows. Idempotent UPSERT on the composite
    PK; a row disappearing from the NSE payload does NOT auto-delete the
    stored row (holidays only accrete during a year — a removal would be an
    exchange-side error and should be operator-reviewed, not silently
    swallowed).

    Read path (Tier 3 of `fetch_holidays`) queries by `exchange` filtered
    to the current IST calendar year. On a cold boot with an empty table
    the code falls back to Tier 4 (direct NSE HTTP fetch) and the cron
    populates the table on its next run.

    `source` values:
      • `'nse_auto'`     — populated by the automated cron (default)
      • `'operator'`     — hand-edited via /admin/settings (future)
      • `'legacy_seed'`  — imported from `_HOLIDAY_CACHE` on first boot
    """
    __tablename__ = "market_holidays"

    exchange: Mapped[str]  = mapped_column(String(10), nullable=False, primary_key=True)
    date: Mapped[datetime] = mapped_column(Date, nullable=False, primary_key=True)
    reason: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    source: Mapped[str]    = mapped_column(String(20), nullable=False, default="nse_auto")
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        Index("ix_market_holidays_exchange_date", "exchange", "date"),
    )


class MarketSpecialSession(Base):
    """Operator-defined special trading sessions that trump all calendar rules.

    A row in this table says: on ``date`` the exchange named ``exchange`` is
    open ONLY during ``[start_time, end_time)`` IST.  This is the HIGHEST-
    precedence rule in ``is_market_open`` — it short-circuits holiday checks,
    regular session windows, and the live-quote probe.

    Typical use: Diwali Muhurat sessions where NSE/MCX hold a 1-hour evening
    session on an otherwise-holiday date.  On any date that has a special-
    session row the exchange is treated as:
      • open   if now.time() in [start_time, end_time)
      • closed  at all other times during that day

    If no row exists for a given (exchange, date) the normal precedence chain
    (holiday → regular sessions → probe) applies unchanged.

    Columns
    -------
    exchange   : Exchange identifier, e.g. "NSE", "MCX".
    date       : Calendar date (IST) of the special session.
    start_time : Session open time (IST), inclusive.
    end_time   : Session close time (IST), exclusive.
    reason     : Human-readable label, e.g. "Diwali Muhurat 2026".
    created_at : Row-creation timestamp (UTC).

    Primary key is ``(exchange, date, start_time)`` so multiple non-overlapping
    windows on the same day are representable (rare but valid).
    """
    __tablename__ = "market_special_sessions"

    exchange:   Mapped[str]      = mapped_column(String(10),  nullable=False, primary_key=True)
    date:       Mapped[datetime] = mapped_column(Date,        nullable=False, primary_key=True)
    start_time: Mapped[datetime] = mapped_column(Time,        nullable=False, primary_key=True)
    end_time:   Mapped[datetime] = mapped_column(Time,        nullable=False)
    reason:     Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    # source: NULL/"manual" = operator-entered (e.g. Diwali Muhurat row via
    # /admin), "nse_auto" = auto-inserted by _task_holiday_refresh from the
    # NSE holiday feed's per-segment evening_session field (2026-10-20,
    # MCX evening-closed holiday granularity fix). Prevents the auto-
    # ingestion job from silently colliding with/overwriting an operator-
    # entered row for the same (exchange, date, start_time).
    source:     Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        Index("ix_special_sessions_exchange_date", "exchange", "date"),
    )


class TickerCalendarVerdict(Base):
    """One row per calendar day recording conn_service's own KiteTicker
    connect-attempt calendar verdict (`backend.brokers.service.
    calendar_gate.conn_should_attempt_connect`, 2026-10-24) — an AUDIT
    TRAIL, not a cache. That function ALWAYS recomputes the verdict
    fresh on every call (process startup + every 30s watchdog tick) and
    upserts this row afterward; it never reads this row back to skip
    recomputation. `market_special_sessions` — the one input that can
    change mid-day (an operator adding a same-day special session) —
    carries no reliable "has this changed since I last looked" signal
    (its reconciliation path DELETEs stale rows rather than updating
    them in place), so there is no cheap way to detect staleness
    without re-querying the same tables the fresh computation already
    reads. This table exists purely so an operator or a future
    consumer has one place to read "what did conn_service decide
    today" — it is deliberately NOT consulted by the connect-decision
    loop itself.

    Rows land in whichever database conn_service's own branch-local
    `async_session` engine resolves to. In the real deployment that is
    always the prod `ramboq` database — conn_service runs from
    `/opt/ramboq` with `deploy_branch=main` always, regardless of which
    environment's broker traffic triggered the check. There is no
    dev-side (`ramboq_dev`) copy of this table's rows.

    Columns
    -------
    date        : Calendar date (IST) this verdict applies to. Primary key.
    verdict     : One of "open" / "closed" / "unknown"
                  (`calendar_gate.CAL_OPEN` / `CAL_CLOSED` / `CAL_UNKNOWN`).
    computed_at : UTC timestamp of the most recent write for this date —
                  every call for the same date overwrites in place, it
                  never inserts a second row.
    detail      : Small, JSON-serialisable summary only (per-segment
                  verdict strings, a couple of booleans) — NEVER raw
                  `market_special_sessions` rows, whose `start_time`/
                  `end_time` are `datetime.time` objects and are not
                  JSON-serialisable. Partial by construction: the
                  computation short-circuits the instant any segment
                  resolves OPEN, so `detail['segments']` may not list
                  every configured segment.
    """
    __tablename__ = "ticker_calendar_verdicts"

    date:        Mapped[datetime] = mapped_column(Date, nullable=False, primary_key=True)
    verdict:     Mapped[str]      = mapped_column(String(10), nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    detail:      Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)


class AppMessage(Base):
    """Unified operator notification + log record.

    Every system event that crosses a notification channel (ntfy, Telegram,
    WebSocket) is also written here so the operator has a single queryable
    source of truth for all messages regardless of delivery channel.

    Retention contract
    ------------------
    retain_until IS NULL  — keep forever (critical / error).
    retain_until IS NOT NULL — delete on or after that date (nightly cleanup).
    _task_post_market_cron runs the DELETE once per night.
    """
    __tablename__ = "app_messages"

    id:           Mapped[int]            = mapped_column(primary_key=True, autoincrement=True)
    created_at:   Mapped[datetime]       = mapped_column(
                      DateTime(timezone=True),
                      nullable=False,
                      default=lambda: datetime.now(timezone.utc),
                      index=True,
                  )
    level:        Mapped[str]            = mapped_column(String(10), nullable=False)
    tags:         Mapped[list]           = mapped_column(PG_ARRAY(String), nullable=False, default=list)
    title:        Mapped[Optional[str]]  = mapped_column(String(255), nullable=True)
    body:         Mapped[str]            = mapped_column(Text, nullable=False, default="")
    account:      Mapped[Optional[str]]  = mapped_column(String(50), nullable=True)
    symbol:       Mapped[Optional[str]]  = mapped_column(String(50), nullable=True)
    data:         Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    retain_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)

    __table_args__ = (
        Index("ix_app_messages_tags",    "tags",         postgresql_using="gin"),
        Index("ix_app_messages_retain",  "retain_until",
              postgresql_where=text("retain_until IS NOT NULL")),
        Index("ix_app_messages_account", "account",
              postgresql_where=text("account IS NOT NULL")),
    )


class ExchangeSchedule(Base):
    """DB-backed exchange schedule — single source of truth for all segment timing.

    Each row represents one named session (or special day override) for a
    named gate (e.g. "NSE", "MCX").  The ``gate`` maps to a set of Kite
    exchange codes via the ``exchanges`` TEXT[] column.

    Default rows (date IS NULL) are the permanent weekday schedule — they
    apply whenever no date-specific row exists for that gate+session_name.
    Date-specific rows override the default for that particular calendar day
    (e.g. special sessions, early-close days).

    The ``NULLS NOT DISTINCT`` option on the unique constraint is required
    on PostgreSQL 15+ so that rows with date=NULL can be deduplicated on
    (gate, NULL, session_name) — without it every INSERT for default rows
    would succeed even when duplicates exist.
    """
    __tablename__ = "exchange_schedule"

    id:                   Mapped[int]             = mapped_column(primary_key=True, autoincrement=True)
    gate:                 Mapped[str]             = mapped_column(String(16), nullable=False)
    exchanges:            Mapped[list[str]]       = mapped_column(PG_ARRAY(String), nullable=False)
    date:                 Mapped[Optional[date]]  = mapped_column(Date, nullable=True)
    weekdays:             Mapped[Optional[list[int]]] = mapped_column(PG_ARRAY(Integer), nullable=True)
    session_name:         Mapped[str]             = mapped_column(String(32), nullable=False, server_default="regular")
    is_open:              Mapped[bool]            = mapped_column(Boolean, nullable=False, default=True)
    open_time:            Mapped[Optional[time]]  = mapped_column(Time, nullable=True)
    close_time:           Mapped[Optional[time]]  = mapped_column(Time, nullable=True)
    snapshot_time:        Mapped[Optional[time]]  = mapped_column(Time, nullable=True)
    snapshot_reset_time:  Mapped[Optional[time]]  = mapped_column(Time, nullable=True)
    reason:               Mapped[Optional[str]]   = mapped_column(String(200), nullable=True)
    source:               Mapped[str]             = mapped_column(String(16), nullable=False, server_default="operator")

    __table_args__ = (
        UniqueConstraint(
            "gate", "date", "session_name",
            name="uq_exchange_schedule_gate_date_session",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_exchange_schedule_gate_date", "gate", "date"),
    )


class LogEvent(Base):
    """Tagged log records at INFO and above. Written by log_store; read by alert agents."""
    __tablename__ = "log_events"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    ts: Mapped[datetime]         = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    process: Mapped[str]         = mapped_column(String(16))
    level: Mapped[str]           = mapped_column(String(10))
    logger: Mapped[str]          = mapped_column(String(120))
    message: Mapped[str]         = mapped_column(Text)
    tags: Mapped[list]           = mapped_column(PG_ARRAY(String(40)), nullable=False)
    extra: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)


class BrokerPnlHistory(Base):
    """Rows ingested from a broker's own historical trade/P&L/ledger
    report — Kite (via Zerodha Kite Console's web Tradebook/P&L report,
    the Playwright-driven scraper `scripts/kite_console_pnl_sync.py`) and
    Dhan (via the REST `Statement` endpoints, `scripts/dhan_pnl_sync.py`).

    Renamed from `KiteConsolePnlSync`/`kite_console_pnl_sync`
    (2026-11-28) — the table has carried a `broker` column since
    2026-11-27 and has never been Kite-exclusive in practice; the old
    name was misleading. See `_migrate_rename_kite_console_pnl_sync_to_broker_pnl_history`
    in `backend/api/database.py` for the in-place rename migration (live
    prod/dev data preserved, not a drop-and-recreate). SCOPE: Kite and
    Dhan only, per explicit operator confirmation — Groww is deliberately
    excluded from this change; `broker` stays a plain string (not a
    `Literal["kite", "dhan"]`) so a future Groww addition needs no
    second migration, but no Groww value is special-cased today.

    Separate from `daily_book` —
    `daily_book` is the snapshot/settlement table every live route reads
    from and has its own strict semantics (see CLAUDE.md's "close_price
    / ltp invariant"); this table is a secondary, broker-reported
    reconciliation source and is never read by any live route.

    Zerodha's sanctioned Kite Connect API has no historical P&L/trade
    report endpoint — `orders()`/`order_history()`/`trades()` take no
    date range, and there is no `get_pnl`/`get_statement` method. The
    web Console's "Reports" page is the only source for a historical
    trade/P&L export, so it is reached via browser automation rather
    than the sanctioned API this app uses everywhere else.

    Idempotency: a given (account, report_type, dedup_key) combination
    is unique. Re-ingesting an overlapping pull upserts in place rather
    than creating a duplicate row — see `build_dedup_key()` in the
    ingestion script for how `dedup_key` is computed per report_type:

      - report_type='tradebook': dedup_key is the broker's own trade_id
        (or a composite of exchange+order_id+trade_id if trade_id alone
        isn't guaranteed globally unique) — a genuinely stable row-level
        key, safe to upsert on across any number of overlapping pulls.
      - report_type='pnl': the Console P&L statement aggregates each
        symbol over the REQUESTED date range, so a partial-range pull
        and a full-range pull are two different numbers for the same
        symbol — they must never collide under one key (that would let
        a later partial-range pull silently overwrite a wider aggregate
        with a narrower one). dedup_key therefore includes the pull's
        own requested range: f"{symbol}:{expiry}:{range_start}:{range_end}".
      - report_type='ledger' (added 2026-11-26): the Funds Statement
        (margin block/reversal, net-obligation, and other cash-ledger
        events; debit/credit/running net_balance). Unlike the other two
        types, ledger rows are NEVER upserted by dedup_key — a running
        `net_balance` shifts whenever Zerodha posts a back-dated
        voucher into an already-pulled range, so a content-addressed
        key would accumulate stale duplicates instead of replacing
        them. `ingest_ledger_rows()` (the ingestion script) instead
        DELETES every existing ledger row for the account whose
        `trade_date` falls in the chunk's own range, then inserts the
        fresh pull, in one transaction — `dedup_key` there is only
        `f"{range_start}:{range_end}:{seq}"` (a per-pull positional
        index), since it only needs to be unique WITHIN one insert
        batch, never stable across pulls. No `symbol`/`exchange`/
        `trade_id`/`order_id` — a ledger entry isn't tied to an
        instrument. `segment` is the literal `'all'` (not 'equity' /
        'derivatives' / 'commodities') because the Funds Statement has
        no segment dimension — it reports Zerodha's one shared margin
        pool across every segment for the account, confirmed live from
        a real export that mixed NSE-EQ and MCX-F&O cost centers in one
        file with no category filter applied. `particulars`/
        `cost_center`/`voucher_type`/`debit`/`credit`/`net_balance` all
        live in `raw_row` only — no new typed columns, so no schema
        migration was needed to add this report type.

    `account` is ALWAYS the masked form (`mask_account()`) — a raw
    broker account code must never reach this table, same invariant as
    every log/alert surface in this codebase.

    `raw_row` keeps the full original parsed row (JSONB) for forward
    compatibility and audit — the typed columns below are the fields
    this app currently cares about; a Console report schema change that
    adds/renames a column doesn't lose data even before this model is
    updated to add a typed column for it.

    `instrument_type` / `symbol_root` (added 2026-11-26): classification
    derived once at ingestion time via `derivatives.parse_tradingsymbol()`
    — never re-derived with a bespoke regex, and never an `endswith('CE'/
    'PE')` check (which would misclassify an equity ticker like RELIANCE
    or BAJFINANCE as an option). `instrument_type` is 'equity' | 'future'
    | 'option'; `symbol_root` is the parsed root for F&O symbols (e.g.
    'GOLDM', 'NIFTY') or the bare symbol itself for equity. See
    `backend.api.algo.pnl_history.classify_instrument()`.

    Accumulation (`backend.api.algo.pnl_history.get_accumulated_pnl()`) picks, per
    (account, segment, symbol, expiry, `pull_range_start`), only the row
    with the LATEST `pull_range_end` — then SUMS across the resulting
    per-month "latest" rows, grouped by (account, segment,
    instrument_type, symbol_root, expiry).

    2026-11-26 redesign, reason stated explicitly (not a migration — the
    table held 0 rows in prod at the time this changed): Kite Console's
    Tradebook/P&L-statement CSV export does not reliably support a
    requested date range wider than ~1 month. Every real PNL pull is
    therefore forced through `chunk_by_calendar_month()` into non-
    overlapping, calendar-month-aligned chunks, and
    `scripts/kite_console_pnl_sync.py:sync_account()` additionally
    floors every PNL chunk's own requested START to the 1st of its
    calendar month (never the tradebook chunk's own, possibly-clipped
    start) — so `pull_range_start` is a stable, month-level anchor
    shared by EVERY pull that ever touched "this symbol, this expiry,
    this calendar month", regardless of which caller (a one-time
    backfill, a later ongoing sync, or a same-month re-run) produced it.

    A bare `SUM(realized_pnl)` across every matching row — the first,
    simpler version of this redesign — was found to double-count on two
    realistic paths before it ever ran for real: re-running the SAME
    month produces a DIFFERENT `pull_range_end` (today's date moves),
    hence a genuinely different `dedup_key`, hence a SECOND row for a
    month already covered; and the FIRST ongoing sync after a one-time
    backfill can genuinely overlap the backfill's own last month (an
    expiry essentially never lands on a calendar-month boundary). The
    per-month-bucket "latest wins" step exists specifically to absorb
    both without a second write ever needing to replace the first one
    in place. Summing across DIFFERENT symbols, and across DIFFERENT
    months for the same symbol+expiry (a position spanning more than
    one calendar month), is correct once each month's own latest-pull
    value has been picked — those are genuinely non-overlapping facts.
    """
    __tablename__ = "broker_pnl_history"

    id:               Mapped[int]            = mapped_column(primary_key=True, autoincrement=True)
    # `broker` (added 2026-11-27) — 'kite' | 'dhan'. Every pre-existing row
    # predates this column (the table carried only Kite Console scraper
    # rows), so the DDL-level `server_default='kite'` both satisfies
    # existing-row backfill (Postgres applies ADD COLUMN ... DEFAULT
    # without a table rewrite — see `_migrate_kite_console_pnl_sync_broker`
    # in database.py) AND is the correct value for every row this table
    # has ever actually held before Dhan's own ingestion
    # (`scripts/dhan_pnl_sync.py`) started writing `broker='dhan'` rows.
    #
    # Deliberately NOT part of `uq_broker_pnl_history_account_type_key`
    # (the account+report_type+dedup_key unique constraint, unchanged) —
    # `account` is always the MASKED form, and the mask shape differs by
    # broker-letter prefix (Kite 'Z#####', Dhan 'D#####', Groww 'G#####' —
    # see `mask_account()`'s own docstring), so a Kite and a Dhan row can
    # never collide on the same masked `account` value in the first place.
    # Adding `broker` to the constraint would be a no-op at best and would
    # force every `ingest_rows()`/`ingest_ledger_rows()` caller (including
    # the already-shipped Kite script) to change their `index_elements`
    # for no behavioural gain.
    broker:           Mapped[str]            = mapped_column(
        String(16), nullable=False, server_default="kite",
    )
    account:          Mapped[str]            = mapped_column(String(16), nullable=False)
    segment:          Mapped[str]            = mapped_column(String(16), nullable=False)  # 'equity' | 'derivatives' | 'commodities'
    report_type:      Mapped[str]            = mapped_column(String(16), nullable=False)  # 'tradebook' | 'pnl' | 'ledger'
    dedup_key:        Mapped[str]            = mapped_column(String(256), nullable=False)
    symbol:           Mapped[Optional[str]]  = mapped_column(String(64), nullable=True)
    exchange:         Mapped[Optional[str]]  = mapped_column(String(16), nullable=True)
    instrument_type:  Mapped[Optional[str]]  = mapped_column(String(16), nullable=True)  # 'equity' | 'future' | 'option'
    symbol_root:      Mapped[Optional[str]]  = mapped_column(String(64), nullable=True)
    expiry:           Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    trade_date:       Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    trade_id:         Mapped[Optional[str]]  = mapped_column(String(64), nullable=True)
    order_id:         Mapped[Optional[str]]  = mapped_column(String(64), nullable=True)
    pull_range_start: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    pull_range_end:   Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    buy_qty:          Mapped[Optional[float]] = mapped_column(Numeric(16, 4), nullable=True)
    sell_qty:         Mapped[Optional[float]] = mapped_column(Numeric(16, 4), nullable=True)
    buy_value:        Mapped[Optional[float]] = mapped_column(Numeric(18, 4), nullable=True)
    sell_value:       Mapped[Optional[float]] = mapped_column(Numeric(18, 4), nullable=True)
    realized_pnl:     Mapped[Optional[float]] = mapped_column(Numeric(18, 4), nullable=True)
    raw_row:          Mapped[dict]           = mapped_column(JSONB, nullable=False, default=dict)
    synced_at:        Mapped[datetime]       = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at:       Mapped[datetime]       = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "account", "report_type", "dedup_key",
            name="uq_broker_pnl_history_account_type_key",
        ),
        Index("ix_broker_pnl_history_account_segment", "account", "segment"),
        Index("ix_broker_pnl_history_symbol", "symbol"),
        Index("ix_broker_pnl_history_expiry", "expiry"),
        Index(
            "ix_broker_pnl_history_root",
            "account", "symbol_root", "instrument_type",
        ),
        # Added alongside `broker` (2026-11-27) — the read-side history
        # routes/MCP tools filter "every Dhan row" / "every Kite row"
        # across accounts.
        Index("ix_broker_pnl_history_broker", "broker"),
    )


# Backward-compat alias — `KiteConsolePnlSync` is the pre-2026-11-28 name.
# Kept only so an out-of-tree reference (if any) doesn't hard-crash on
# import; every in-tree reference uses `BrokerPnlHistory` directly.
KiteConsolePnlSync = BrokerPnlHistory
