"""
JWT auth endpoints.

POST /api/auth/login     — validate credentials, return access token + user info
POST /api/auth/register  — create a new user account (partner role by default)
POST /api/auth/logout    — client-side token discard (stateless)
GET  /api/auth/me        — decode token, return user profile

Users are stored in SQLAlchemy DB (data/ramboq.db).
On first startup with an empty DB, any non-empty credentials are accepted (stub mode)
so you can sign in immediately and create real users.
"""

import asyncio
import base64
import hashlib
import hmac as _hmac
import os
import secrets as _stdlib_secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
import msgspec
from litestar import Controller, Request, get, post
from litestar.exceptions import HTTPException
from litestar.response import Redirect
from sqlalchemy import func, or_, select, update

from backend.api.auth_guard import jwt_guard
from backend.api.database import async_session
from backend.api.models import AuthToken, ImpersonationEvent, User
from backend.api.rate_limit import make_rate_limit_guard
from backend.shared.helpers.mail_utils import send_email
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import (
    is_prod_branch,
    secrets,
    validate_email,
    validate_password_standard,
)

logger = get_logger(__name__)

_JWT_ALGORITHM = "HS256"
_TOKEN_TTL_SECONDS = 24 * 3600  # 24 hours

# Auth rate-limit parameters — adjust here to change all guards at once.
# /login: 5 attempts / 60 s — covers genuine wrong-password retries without enabling brute-force.
_RATE_LOGIN_LIMIT, _RATE_LOGIN_WINDOW        = 5, 60
# /forgot-password and /reset-password: 3 / 60 s — each hit dispatches an email token.
_RATE_FORGOT_LIMIT, _RATE_FORGOT_WINDOW      = 3, 60
_RATE_RESET_LIMIT, _RATE_RESET_WINDOW        = 3, 60
# /register: 3 / 300 s (5 min) — account creation triggers email verification.
_RATE_REGISTER_LIMIT, _RATE_REGISTER_WINDOW  = 3, 300
# /verify-email: 10 / 60 s — client may retry on slow delivery.
_RATE_VERIFY_LIMIT, _RATE_VERIFY_WINDOW      = 10, 60

_login_rate_limit        = make_rate_limit_guard(limit=_RATE_LOGIN_LIMIT, window_seconds=_RATE_LOGIN_WINDOW)
_forgot_pw_rate_limit    = make_rate_limit_guard(limit=_RATE_FORGOT_LIMIT, window_seconds=_RATE_FORGOT_WINDOW)
_reset_pw_rate_limit     = make_rate_limit_guard(limit=_RATE_RESET_LIMIT, window_seconds=_RATE_RESET_WINDOW)
_register_rate_limit     = make_rate_limit_guard(limit=_RATE_REGISTER_LIMIT, window_seconds=_RATE_REGISTER_WINDOW)
_verify_email_rate_limit = make_rate_limit_guard(limit=_RATE_VERIFY_LIMIT, window_seconds=_RATE_VERIFY_WINDOW)


def _jwt_secret() -> str:
    secret = secrets.get("jwt_secret") or secrets.get("cookie_secret", "")
    if not secret:
        raise RuntimeError("jwt_secret / cookie_secret not set in secrets.yaml")
    return secret


_IMPERSONATE_TTL_SECONDS = 30 * 60  # 30 minutes


def _make_token(user: User, *, imp_by: Optional[str] = None, ttl_seconds: Optional[int] = None) -> str:
    """Encode every claim future guards may need: role, email_verified,
    token_version (tv). The legacy `is_super` claim was retired —
    role='designated' is the new top tier. Bumping User.token_version
    invalidates every JWT that carries the old tv on the next request
    that hits a guard performing the DB check.

    Impersonation: when an admin / designated takes a support session,
    they call POST /api/auth/impersonate/{target_username}, which mints
    a JWT for `user=target` BUT stamped with `imp_by=actor.username`
    and a shortened TTL (30 min default). Routes that block or
    decorate based on impersonation read `imp_by` from the decoded
    payload. POST /api/auth/stop-impersonate returns a fresh normal
    JWT for the actor (no imp_by claim).
    """
    ttl = ttl_seconds if ttl_seconds is not None else _TOKEN_TTL_SECONDS
    payload = {
        "sub":            user.username,
        "role":           user.role,
        "display_name":   user.display_name,
        "contribution":   user.contribution or 0,
        "email_verified": bool(user.email_verified),
        "tv":             int(user.token_version or 1),
        "iat":            int(time.time()),
        "exp":            int(time.time()) + ttl,
    }
    if imp_by:
        payload["imp_by"] = imp_by
    return jwt.encode(payload, _jwt_secret(), algorithm=_JWT_ALGORITHM)


def verify_token(token: str) -> Optional[dict]:
    """Verify a JWT and return the full payload dict. Returns None if
    invalid/expired. Signature + expiry only — token_version DB check
    happens in the async route handlers, not in the sync guard."""
    try:
        return jwt.decode(token, _jwt_secret(), algorithms=[_JWT_ALGORITHM])
    except jwt.PyJWTError:
        return None


# ---------------------------------------------------------------------------
# Password hashing — PBKDF2-SHA256 with cryptographic salt
# ---------------------------------------------------------------------------

def hash_password(password: str) -> str:
    """PBKDF2-SHA256 with a 16-byte os.urandom salt — independent of the
    password input (the prior implementation derived the salt from the
    password itself, weakening the salting guarantee)."""
    salt = base64.b64encode(os.urandom(16)).decode()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 260_000)
    return f"pbkdf2_sha256$260000${salt}${base64.b64encode(dk).decode()}"


def _check_password(password: str, stored: str) -> bool:
    """Constant-time PBKDF2 verification. The earlier implementation used
    Python's `==` on the base64 strings, which short-circuits on the
    first differing byte and creates a timing oracle for password
    guessing. `hmac.compare_digest` runs in time linear to the input
    length regardless of where the mismatch is."""
    try:
        _, iterations, salt, stored_b64 = stored.split("$", 3)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iterations))
        return _hmac.compare_digest(base64.b64encode(dk).decode(), stored_b64)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Email + verification helpers
# ---------------------------------------------------------------------------

_VERIFY_TTL_MINUTES = 60   # email verification link is good for 1 hour
_RESET_TTL_MINUTES  = 30   # password-reset link is good for 30 minutes


def _public_url() -> str:
    """Branch-aware base URL the verification / reset links land on."""
    return "https://ramboq.com" if is_prod_branch() else "https://dev.ramboq.com"


async def _issue_auth_token(session, user_id: int, purpose: str, ttl_minutes: int) -> str:
    """Mint an AuthToken row and return the raw token string. The DB stores
    the same string (32 bytes hex = 64 chars, fits the unique-indexed
    column). Single-use semantics live on the consumer side via used_at."""
    token = _stdlib_secrets.token_hex(32)
    row = AuthToken(
        user_id=user_id,
        purpose=purpose,
        token=token,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes),
    )
    session.add(row)
    return token


def _dispatch_async(callable_, /, *args, **kwargs) -> None:
    """Fire-and-forget an SMTP send so the request handler returns at
    the same speed regardless of whether an email actually goes out.

    Two reasons for this:
    1. Closes the timing side-channel on /forgot-password — both miss
       and hit return in <50 ms instead of <50 ms vs ~3 s (Gmail TLS).
    2. Avoids blocking the response on a flaky SMTP path; failures land
       in the log and don't 500 the user-facing flow.

    `asyncio.to_thread` runs the sync `send_email` off the event loop;
    `asyncio.create_task` schedules it without awaiting. If the loop
    isn't running (CLI / tests), we fall back to a synchronous call.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # No loop (CLI). Fire synchronously.
        callable_(*args, **kwargs)
        return
    loop.create_task(asyncio.to_thread(callable_, *args, **kwargs))


# 2026-10 routing-tree plan — `"auth"` was added to `LOG_TAG_TOKENS` so
# `USER_REGISTERED_AGENT` can match the new registration log line below
# (`_registration_alert_extra()`). `log_store.py:tags_for()` auto-tags
# any log call with NO explicit `extra={"tags": [...]}` using the last
# dotted component of its logger's name — `backend.api.routes.auth` for
# every bare call in this module. Before `"auth"` was a known alert
# tag, every bare WARNING+ call below was invisible to the whole alert
# pipeline (not alert-shaped). Adding `"auth"` to the vocabulary
# retroactively made all of them alert-shaped too, and since none of
# them carry `alert_event="user_registered"`, every one would newly
# fall through to `UNROUTED_ALERT_AGENT`'s catch-all — paging Telegram
# + ntfy(high), with no dedup, every time any of them fires.
# `"auth_internal"` is a deliberately UNREGISTERED tag (never added to
# `LOG_TAG_TOKENS`) — tagging these calls with it bypasses the
# logger-name fallback (owner tags now non-empty) without exposing them
# to the catch-all, restoring their exact pre-"auth"-tag invisibility.
# See `backend/tests/test_alert_routing.py`'s
# `test_auth_internal_tagged_records_never_reach_the_catch_all`.
_AUTH_INTERNAL_TAGS = {"tags": ["auth_internal"]}


def _send_verify_email(display_name: str, email: str, token: str) -> None:
    """Fire-and-forget verification email. Uses the existing send_email
    helper which honours the `mail` capability flag — on dev with mail=False
    the body is logged instead of sent."""
    # Link goes straight to the backend endpoint — it validates the
    # token and then 302s to /signin?verified=1|0 so the user never sees
    # the API URL in their browser bar.
    link = f"{_public_url()}/api/auth/verify-email?token={token}"
    body = f"""\
<p>Hi {display_name},</p>
<p>Welcome to <b>RamboQuant</b>. Click the link below to verify your email
address. The link expires in {_VERIFY_TTL_MINUTES} minutes.</p>
<p><a href="{link}">{link}</a></p>
<p>After verification, an admin will approve your account before you can
sign in. You'll get a separate confirmation email once that happens.</p>
<p>If you didn't sign up for RamboQuant, you can ignore this message.</p>
<p>— RamboQuant</p>
"""
    ok, msg = send_email(display_name, email, "RamboQuant: verify your email", body)
    if not ok:
        logger.warning(f"Auth: verify email send failed for {email!r}: {msg}", extra=_AUTH_INTERNAL_TAGS)


def _send_reset_email(display_name: str, email: str, token: str) -> None:
    link = f"{_public_url()}/auth/reset?token={token}"
    body = f"""\
<p>Hi {display_name or 'there'},</p>
<p>You (or someone using your email) requested a password reset on
<b>RamboQuant</b>. Click the link below to set a new password. The link
expires in {_RESET_TTL_MINUTES} minutes.</p>
<p><a href="{link}">{link}</a></p>
<p>If you didn't request this, you can safely ignore the message — your
existing password will continue to work.</p>
<p>— RamboQuant</p>
"""
    ok, msg = send_email(display_name or email, email, "RamboQuant: password reset", body)
    if not ok:
        logger.warning(f"Auth: reset email send failed for {email!r}: {msg}", extra=_AUTH_INTERNAL_TAGS)


def _registration_alert_extra(username: str, email: str) -> dict:
    """Single source of truth for the `extra` dict the new-registration
    log line carries — both the real producer (`register()` below) and
    `test_alert_golden.py`'s golden test build their record from THIS
    function, so a typo in `alert_event` (or any other key) can't
    silently diverge between what actually ships and what the test
    pins (same pattern `test_fill_delivery_golden_via_event_agent`
    already uses: capture the real producer's own `extra`, don't
    hand-build a second copy of it).

    2026-10 plain-text reversal: `username`/`email` are used verbatim,
    no `html.escape()` — the shared `generic_notice` renderer now treats
    `body` as plain text for both Telegram and ntfy (no parse mode, no
    `_html_to_plain` pass — see `event_agents.py:_render_deploy_sync`).
    Escaping here would show literal `&lt;`/`&amp;` text in the
    notification instead of the real username/email.

    2026-11-06 (operator SSOT instruction: "the source is process that
    generated error... keeping the name as agent is not correct") — this
    producer never had any identity mechanism at all (a real, documented
    gap, not a migration) — `source_type`/`source_name` give it one:
    self-registration is a genuinely un-caused process, never "manual"
    or a real agent action."""
    return {
        # "alert" added additively (2026-10-25 tag-unification) so
        # USER_REGISTERED_AGENT's condition (now tag="alert") matches —
        # this agent was NOT in the original unification brief's own
        # enumeration; included under the brief's own stated rule and
        # flagged explicitly in that pass's report.
        "tags": ["auth", "alert"], "alert_event": "user_registered",
        "title": "New user registered",
        "body": f"{username} ({email}) registered and is pending admin approval.",
        "source_type": "process", "source_name": "User registration",
    }


def _notify_admins_new_registration(user: User) -> None:
    """Email the alert_emails list when a new partner registers so an
    admin knows to approve. Best-effort — failures get logged, never raised."""
    recipients = secrets.get("alert_emails", []) or []
    if not recipients:
        return
    body = f"""\
<p>A new RamboQuant account is awaiting approval.</p>
<table style="border-collapse:collapse">
  <tr><td><b>Username</b></td><td>{user.username}</td></tr>
  <tr><td><b>Display name</b></td><td>{user.display_name}</td></tr>
  <tr><td><b>Email</b></td><td>{user.email}</td></tr>
  <tr><td><b>Phone</b></td><td>{user.phone or '—'}</td></tr>
</table>
<p>Approve or reject from the <a href="{_public_url()}/admin/users">admin
users page</a>.</p>
"""
    for addr in recipients:
        try:
            ok, msg = send_email("Admin", addr, f"RamboQuant: new registration — {user.username}", body)
            if not ok:
                logger.warning(f"Auth: admin notify failed for {addr!r}: {msg}", extra=_AUTH_INTERNAL_TAGS)
        except Exception as exc:  # noqa: BLE001 — defensive, never block register
            logger.warning(f"Auth: admin notify exception for {addr!r}: {exc}", extra=_AUTH_INTERNAL_TAGS)


# ---------------------------------------------------------------------------
# Schemas (msgspec)
# ---------------------------------------------------------------------------

class LoginRequest(msgspec.Struct):
    username: str
    password: str


class LoginResponse(msgspec.Struct):
    access_token: str
    username: str
    role: str
    display_name: str
    must_change_password: bool = False
    token_type: str = "bearer"
    expires_in: int = _TOKEN_TTL_SECONDS


class RegisterRequest(msgspec.Struct):
    username: str
    password: str
    display_name: str
    email: str = ""
    phone: str = ""
    pan: str = ""


class UserProfile(msgspec.Struct):
    username: str
    role: str
    display_name: str
    contribution: float
    # Capability list — what this role can do, per the rbac matrix.
    # Mirrored to the frontend at /me so UI gates (hide nav items,
    # disable buttons, branch flow) don't need to re-implement the
    # role→cap mapping client-side. Always present even for legacy
    # tokens; empty list is a safe default (treated as observer).
    caps: list[str] = []


class LogoutResponse(msgspec.Struct):
    detail: str


class ForgotPasswordRequest(msgspec.Struct):
    """Either username or email is fine — we look up by both. Single
    field so the UI stays a single text box."""
    identifier: str


class ResetPasswordRequest(msgspec.Struct):
    token: str
    password: str


class ChangePasswordRequest(msgspec.Struct):
    """Used by the post-admin-reset force-change flow. The current JWT
    is the only credential — the user JUST signed in with the
    admin-supplied password and the auth_guard let them through to
    /change-password specifically because must_change_password=True."""
    password: str


# ---------------------------------------------------------------------------
# Firm NAV — shared computation
# ---------------------------------------------------------------------------

# Short module-level cache so the public unauthenticated endpoint can't
# be used to hammer broker.holdings() / broker.margins() at unbounded
# rate. NAV moves slow enough that a 30 s memo is operationally fine.
_NAV_CACHE: dict = {"ts": 0.0, "value": None}
_NAV_TTL_SEC = 30.0

# Separate from _NAV_CACHE (which is TTL-gated and gets overwritten every
# poll, success or failure): holds the last result _compute_firm_nav()
# EVER computed without hitting the outer except block, no expiry. On a
# hard failure (`_algo_compute_firm_nav()` or the holdings/positions
# direct-fetch raising something unexpected — NOT the ordinary
# one-account-degraded case, which `algo.nav.compute_firm_nav()` itself
# now freezes to LKG and surfaces via `errors`), this is the
# "last-known-good" value served instead of resetting firm_nav to a bare
# 0.0 — see CLAUDE.md "Staleness indicator freeze rule". Mirrors
# positions.py/holdings.py's LKG-substitution pattern at the auth.py
# layer, which has no broker-level per-account attrs to inspect (this
# function aggregates ACROSS accounts into one scalar).
_NAV_LAST_GOOD: dict = {"ts": 0.0, "value": None}


def _auth_nav_pnl_from_intraday(intraday_equity: object) -> "tuple[float, float, str]":
    """Extract (day_pnl, cum_pnl, as_of_iso) from the live intraday-equity deque.

    Caller guarantees the deque is non-empty.
    """
    _last = intraday_equity[-1]
    ts, day_pnl, cum_pnl = _last[0], _last[1], _last[2]
    return float(day_pnl), float(cum_pnl), ts


def _auth_nav_pnl_fallback(
    total_h: "pd.DataFrame",
    total_p: "pd.DataFrame",
    pos_pnl: float,
) -> "tuple[float, float, str]":
    """Off-hours fallback P&L: sum holdings + positions day_change_val / pnl.

    Returns (day_pnl, cum_pnl, as_of_iso). as_of_iso is UTC now.
    """
    firm_day_pnl = 0.0
    if not total_h.empty and 'day_change_val' in total_h.columns:
        firm_day_pnl += float(total_h['day_change_val'].iloc[0] or 0)
    if not total_p.empty and 'day_change_val' in total_p.columns:
        firm_day_pnl += float(total_p['day_change_val'].iloc[0] or 0)
    firm_cum_pnl = pos_pnl
    if not total_h.empty and 'pnl' in total_h.columns:
        firm_cum_pnl += float(total_h['pnl'].iloc[0] or 0)
    return firm_day_pnl, firm_cum_pnl, datetime.now(timezone.utc).isoformat()


def _auth_nav_total_row(df: "pd.DataFrame") -> "pd.DataFrame":
    """Return the TOTAL summary row from a holdings/positions summary DataFrame."""
    if df.empty:
        return df
    return df[df['account'] == 'TOTAL']


def _auth_nav_pos_pnl(total_p: "pd.DataFrame") -> float:
    """Extract the TOTAL-row pnl scalar from a positions summary."""
    if not total_p.empty and 'pnl' in total_p.columns:
        return float(total_p['pnl'].iloc[0] or 0)
    return 0.0


async def _auth_nav_live_session_fallback(
    df_h: "pd.DataFrame", df_p: "pd.DataFrame",
    total_h: "pd.DataFrame", total_p: "pd.DataFrame", pos_pnl: float,
) -> "tuple[float, float, str]":
    """Day/cum P&L when `_intraday_equity` hasn't filled yet but a market
    segment is genuinely open (the narrow window right after a restart
    during market hours). Applies the baseline-diff stale-close override
    to `df_h`/`df_p` then rebuilds the summary — the SAME convergence
    `_perf_fetch_all_broker_data` / `_run_close_once` (background.py)
    already apply — before falling through to `_auth_nav_pnl_fallback`.
    Safe to call a live broker-anchored baseline here specifically
    because `today_08` (`_fetch_snapshot_close_map`'s fixed cutoff)
    correctly anchors to THIS live session's own 08:00 IST start while a
    session is actually in progress. On any DB error, falls back to the
    pre-override (legacy) sums rather than raising (2026-09 Day P&L audit
    round 3, item #3)."""
    from backend.api.background import _rebuild_holdings_summary, _rebuild_positions_summary
    try:
        from backend.api.routes.holdings import (
            _override_stale_close_for_holdings, _pin_pending_open_holdings,
        )
        from backend.api.routes.positions import (
            _override_stale_close_from_snapshot, _resolve_pending_open_exchanges,
            _pin_pending_open_rows,
        )
        from backend.api.helpers.snapshot_gate import prewarm_pending_open_segments
        await _override_stale_close_for_holdings(df_h)
        await _override_stale_close_from_snapshot(df_p)
        # Item 1 (2026-10-22) — `_any_segment_open()` (this function's own
        # caller gate) is the BROAD broker-connectivity window, exactly
        # the gap the live incident exploited: this fallback can run at
        # 08:47 IST, before MCX's real 09:00 session start, and feed a
        # phantom Day P&L straight into firm-NAV / the NavStrip P badge
        # without this pin. `_fetch_holdings_direct`/`_fetch_positions_
        # direct` (this function's own callers) run no later backstop of
        # their own after this point, so pinning here before the summary
        # rebuild is safe and final.
        if not df_h.empty and 'exchange' in df_h.columns:
            await prewarm_pending_open_segments(
                {str(e).upper() for e in df_h['exchange'].dropna().unique()}
            )
            _pin_pending_open_holdings(df_h)
        if not df_p.empty and 'exchange' in df_p.columns:
            await prewarm_pending_open_segments(
                {str(e).upper() for e in df_p['exchange'].dropna().unique()}
            )
            _pin_pending_open_rows(df_p, _resolve_pending_open_exchanges(df_p))
        sum_h = _rebuild_holdings_summary(df_h)
        sum_p = _rebuild_positions_summary(df_p)
        total_h = _auth_nav_total_row(sum_h)
        total_p = _auth_nav_total_row(sum_p)
        pos_pnl = _auth_nav_pos_pnl(total_p)
    except Exception as _oe:
        logger.warning(
            f"_compute_firm_nav: live-session baseline-diff override "
            f"failed (falling back to legacy day_change_val sums): {_oe}",
            extra=_AUTH_INTERNAL_TAGS,
        )
    return _auth_nav_pnl_fallback(total_h, total_p, pos_pnl)


async def _auth_nav_legacy_broker_fallback() -> "tuple[float, float, str]":
    """Last-resort LIVE BROKER fetch for the closed-hours Day/Cum P&L
    path — used ONLY when BOTH closed-hours snapshot readers
    (`_positions_snapshot` / `_holdings_snapshot`) come back unavailable
    (e.g. a cold-start process with no `daily_book` row yet, or a
    swallowed DB error inside either reader).

    2026-10-30 fix: this fetch used to run UNCONDITIONALLY at the top of
    `_compute_firm_nav`, before the open/closed branch even looked at
    the snapshot readers — so a cache-miss on the PUBLIC, unauthenticated
    `/api/auth/firm-nav` route called the live broker every ~30s
    regardless of day/hour, even on a genuinely closed Saturday with a
    perfectly good `daily_book` snapshot sitting right there. Extracted
    into its own lazy helper so the common case (a real snapshot exists)
    never reaches the broker at all — this is now the ONLY broker call
    left anywhere in the closed-hours path, reached only from the two
    double-failure branches in `_auth_nav_closed_hours_fallback` below."""
    from backend.api.background import _fetch_holdings_direct, _fetch_positions_direct
    import asyncio as _asyncio
    from concurrent.futures import ThreadPoolExecutor as _TPE
    try:
        loop = _asyncio.get_running_loop()
        with _TPE(max_workers=2) as ex:
            df_h_fut = loop.run_in_executor(ex, _fetch_holdings_direct)
            df_p_fut = loop.run_in_executor(ex, _fetch_positions_direct)
            _df_h, sum_h = await df_h_fut
            _df_p, sum_p = await df_p_fut
    except Exception as _fe:
        logger.warning(
            f"_compute_firm_nav: legacy closed-hours broker fallback "
            f"fetch failed: {_fe}", extra=_AUTH_INTERNAL_TAGS,
        )
        import pandas as _pd
        sum_h, sum_p = _pd.DataFrame(), _pd.DataFrame()
    total_h = _auth_nav_total_row(sum_h)
    total_p = _auth_nav_total_row(sum_p)
    pos_pnl = _auth_nav_pos_pnl(total_p)
    return _auth_nav_pnl_fallback(total_h, total_p, pos_pnl)


async def _auth_nav_closed_hours_fallback() -> "tuple[float, float, str]":
    """Day/cum P&L when the market is FULLY CLOSED — CANONICAL
    closed-hours gate (CLAUDE.md "Closed-hours route gate"): never
    DERIVE Day P&L from a live-fetch-anchored baseline here, and never
    call the live broker in the common case (2026-10-30 fix — this
    function used to receive pre-fetched `total_h`/`total_p`/`pos_pnl`
    computed by an UNCONDITIONAL broker fetch at the top of
    `_compute_firm_nav`; that fetch is now gone, and the only broker call
    left is the lazy `_auth_nav_legacy_broker_fallback()` below, reached
    only when both snapshot readers also fail).

    Reuses the already-anchored closed-hours snapshot readers
    (`_positions_snapshot` / `_holdings_snapshot` — item #1's fixed
    captured_at-derived baseline anchor) instead, so this NAV path shows
    the SAME frozen last-session figure `/api/positions` and
    `/api/holdings` already serve when closed. Falls back to the legacy
    broker fetch only when BOTH snapshot readers come back empty (they
    catch their own DB errors internally and return `None` rather than
    raising — see each function's docstring — so a bare `except Exception`
    here would never actually observe a DB failure; the explicit
    `is None` check below is what makes the fallback reachable) or on any
    unexpected exception (2026-09 Day P&L audit round 3, item #3
    follow-up)."""
    try:
        from backend.api.routes.positions import _positions_snapshot
        from backend.api.routes.holdings import _holdings_snapshot
        pos_snap, hold_snap = await asyncio.gather(
            _positions_snapshot(), _holdings_snapshot()
        )
        if pos_snap is None and hold_snap is None:
            logger.warning(
                "_compute_firm_nav: closed-hours snapshot path returned no "
                "data (positions and holdings snapshots both unavailable) "
                "— falling back to legacy live-fetch sums",
                extra=_AUTH_INTERNAL_TAGS,
            )
            return await _auth_nav_legacy_broker_fallback()
        _p_total = next(
            (r for r in (pos_snap.summary if pos_snap else []) if r.account == 'TOTAL'),
            None,
        )
        _h_total = next(
            (r for r in (hold_snap.summary if hold_snap else []) if r.account == 'TOTAL'),
            None,
        )
        firm_day_pnl = (
            (_p_total.day_change_val if _p_total else 0.0)
            + (_h_total.day_change_val if _h_total else 0.0)
        )
        firm_cum_pnl = (
            (_p_total.pnl if _p_total else 0.0)
            + (_h_total.pnl if _h_total else 0.0)
        )
        as_of_iso = (
            (pos_snap.as_of if pos_snap else None)
            or (hold_snap.as_of if hold_snap else None)
            or datetime.now(timezone.utc).isoformat()
        )
        return firm_day_pnl, firm_cum_pnl, as_of_iso
    except Exception as _se:
        logger.warning(
            f"_compute_firm_nav: closed-hours snapshot path failed "
            f"(falling back to legacy live-fetch sums): {_se}",
            extra=_AUTH_INTERNAL_TAGS,
        )
        return await _auth_nav_legacy_broker_fallback()


async def _compute_firm_nav() -> tuple[float, float, float, str, bool]:
    """Return (firm_nav, firm_day_pnl, firm_cum_pnl, as_of_iso, stale).

    Delegates to `backend.api.algo.nav.compute_firm_nav` so the NAV
    number rendered on NavCard stays in sync with the NAV grid TOTAL
    row on /performance. Operator: "firm nav card should be in sync
    with nav total in the grid. It should use the same code."

    Single source of truth for the v4 formula:
        firm_nav = Σ (cash_sod + option_premium)        ← Cash term
                 + Σ positions.unrealised                ← Pos MTM
                 + Σ holdings.cur_val                    ← Holdings MTM

    day_pnl / cum_pnl come from the live intraday-equity deque
    when populated; off-hours falls back to the historical pattern
    (holdings.day_change + positions.pnl) so the NavCard P&L line
    keeps a useful number even when the live ticker is down.

    `stale` (2026-09-27 council audit, Bug 1 live-serving-path
    extension): True when either (a) `algo.nav.compute_firm_nav()`
    itself reported per-account `errors` (a degraded-but-frozen leg —
    the number is real, just partially stale), or (b) this function's
    own outer try/except caught an unexpected failure, in which case
    `firm_nav`/`firm_day_pnl`/`firm_cum_pnl` are the LAST successfully
    computed values (`_NAV_LAST_GOOD`) rather than a fresh 0.0 — a hard
    failure must never present as "the firm genuinely has ₹0 NAV" with
    no signal to distinguish the two (CLAUDE.md "Staleness indicator
    freeze rule"). `_NAV_LAST_GOOD` has no expiry (unlike `_NAV_CACHE`'s
    30 s TTL) so a prolonged outage keeps serving the last good number,
    still marked stale, rather than eventually decaying to 0.0.
    """
    import time
    now_ts = time.time()
    cached = _NAV_CACHE.get("value")
    if cached is not None and (now_ts - _NAV_CACHE["ts"]) < _NAV_TTL_SEC:
        return cached

    from backend.api.algo.nav import compute_firm_nav as _algo_compute_firm_nav
    from backend.api.background import (
        _intraday_equity,
        _intraday_equity_date,
        _fetch_holdings_direct,
        _fetch_positions_direct,
    )
    from backend.shared.helpers.date_time_utils import timestamp_indian
    from backend.api.helpers.snapshot_gate import _any_segment_open
    import asyncio as _asyncio
    from concurrent.futures import ThreadPoolExecutor as _TPE

    firm_nav     = 0.0
    firm_day_pnl = 0.0
    firm_cum_pnl = 0.0
    as_of_iso    = datetime.now(timezone.utc).isoformat()
    nav_errors: list = []
    # Narrower than nav_errors — only legs with NO last-known-good
    # available anywhere (the number is actually wrong), not the
    # broader "something was degraded but still froze to a real value"
    # signal. See algo/nav.py's `_UNDERSTATED_TAG` docstring. Initialized
    # here (not just inside the try) so `outer_failed or nav_understated`
    # below is never at risk of a NameError regardless of exactly where
    # in the try block a future edit might raise.
    nav_understated: list = []
    outer_failed = False

    try:
        # Canonical NAV from algo.nav.compute_firm_nav — same code the
        # PerformancePage NAV grid uses (v4 formula, validated against
        # operator-visible per-account breakdown).
        snap = await _algo_compute_firm_nav()
        firm_nav = float(snap.get("nav") or 0.0)
        nav_errors = list(snap.get("errors") or [])
        nav_understated = list(snap.get("understated") or [])

        # Day / cum P&L still need the legacy holdings+positions
        # summary path for the fallback shape (the broker's per-row
        # day_change_val + pnl). Run holdings/positions only — funds
        # already consumed inside compute_firm_nav.
        #
        # Prefer the deque for P&L (already running totals) when alive.
        # Buffer carries (ts, day, cum, ...) per tick. When empty, branch
        # on whether a market segment is genuinely open: a live session
        # can still safely use a live-fetch-anchored baseline
        # (`_auth_nav_live_session_fallback`); a fully closed market must
        # never call the live broker for Day P&L — it reuses the already-
        # anchored closed-hours snapshot readers instead
        # (`_auth_nav_closed_hours_fallback`). See each helper's docstring
        # for the full rationale (2026-09 Day P&L audit round 3, item #3
        # + its closed-hours follow-up).
        #
        # Market-hours gate (2026-10-30 fix): the raw broker fetch below
        # used to run UNCONDITIONALLY, before this very branch decided
        # whether it was even needed — so a cache-miss on the PUBLIC,
        # unauthenticated `/api/auth/firm-nav` route called the live
        # broker every ~30s regardless of day/hour (live-reported
        # repeated kite.positions/holdings 502s on a closed Saturday).
        # It is now fetched ONLY on the one branch that actually consumes
        # it (`_intraday_equity` empty AND a segment genuinely open) —
        # the closed-hours branch calls the broker only as the lazy,
        # last-resort fallback inside `_auth_nav_closed_hours_fallback`
        # itself (both snapshot readers also unavailable). Never call
        # the broker when closed: operator: "it is not supposed to do
        # any broker activity ... during market close hours."
        #
        # Stale-session guard (2026-12-02 fix — operator: "I want the
        # accurate timestamp when performance page and nav card
        # timestamp when refresh"): `_intraday_equity` is only CLEARED
        # lazily, on the next append after an IST calendar-date rollover
        # (`_perf_append_intraday_equity` in background.py) — and no
        # append happens at all while every segment stays closed (the
        # performance-refresh cycle `continue`s before reaching the
        # append call). So after market close, and all weekend, the
        # deque keeps serving Friday's LAST tick — both its P&L numbers
        # AND its `as_of_iso` timestamp — making NavCard's "as of" look
        # frozen at last Friday evening while the PerformancePage
        # timestamp row (a live fetch time) keeps advancing to "now"
        # against the exact same underlying frozen data. Treat the deque
        # as effectively empty once its own marker date no longer
        # matches today's IST calendar date, so this falls through to
        # the branches below exactly as if `_intraday_equity` were
        # empty — reaching `_auth_nav_closed_hours_fallback()`, which
        # reads the REAL current `daily_book` snapshot and its own
        # accurate, non-stale `as_of`.
        _intraday_is_today = (
            _intraday_equity_date is not None
            and _intraday_equity_date == timestamp_indian().date()
        )
        if _intraday_equity and _intraday_is_today:
            firm_day_pnl, firm_cum_pnl, as_of_iso = _auth_nav_pnl_from_intraday(
                _intraday_equity
            )
        elif await _asyncio.to_thread(_any_segment_open):
            # Isolated in its own try/except (2026-09, companion to
            # `_fetch_positions_direct`'s `_is_positions_outage` guard):
            # a masked broker outage now raises instead of silently
            # returning a fake-empty summary. Without this inner guard,
            # that raise would propagate to the OUTER except below and
            # abort the whole function. On failure here, fall through
            # with empty frames so `_auth_nav_live_session_fallback`
            # degrades to its own pre-override sums rather than aborting.
            loop = _asyncio.get_running_loop()
            try:
                with _TPE(max_workers=2) as ex:
                    df_h_fut = loop.run_in_executor(ex, _fetch_holdings_direct)
                    df_p_fut = loop.run_in_executor(ex, _fetch_positions_direct)
                    df_h, sum_h = await df_h_fut
                    df_p, sum_p = await df_p_fut
            except Exception as _fe:
                logger.warning(f"_compute_firm_nav: holdings/positions fetch failed: {_fe}", extra=_AUTH_INTERNAL_TAGS)
                import pandas as _pd
                df_h, sum_h, df_p, sum_p = (
                    _pd.DataFrame(), _pd.DataFrame(), _pd.DataFrame(), _pd.DataFrame()
                )
            total_h = _auth_nav_total_row(sum_h)
            total_p = _auth_nav_total_row(sum_p)
            pos_pnl = _auth_nav_pos_pnl(total_p)
            firm_day_pnl, firm_cum_pnl, as_of_iso = await _auth_nav_live_session_fallback(
                df_h, df_p, total_h, total_p, pos_pnl
            )
        else:
            firm_day_pnl, firm_cum_pnl, as_of_iso = await _auth_nav_closed_hours_fallback()
    except Exception as e:
        logger.warning(f"_compute_firm_nav: broker fetch failed: {e}", extra=_AUTH_INTERNAL_TAGS)
        outer_failed = True

    if outer_failed or nav_understated:
        # Freeze to the last successfully computed figure instead of
        # serving THIS call's own number — a hard failure (outer_failed)
        # must never look like a genuine ₹0 firm NAV, and an understated
        # compute (nav_understated non-empty — algo.nav.compute_firm_nav
        # itself found a leg with NO last-known-good available anywhere,
        # so ITS number is genuinely wrong) must not surface that wrong
        # number just because this call technically didn't raise
        # (2026-09-27 council audit follow-up: the common degraded case
        # goes through algo.nav.compute_firm_nav()'s own internal
        # per-phase try/except now, so it essentially never raises here
        # any more — gating freeze on outer_failed alone left this, the
        # MORE common path, completely unprotected). Cold start (never
        # succeeded once) has nothing to freeze to; this call's own
        # number is unavoidable there, but `stale` still signals the
        # degradation either way.
        last_good = _NAV_LAST_GOOD.get("value")
        if last_good is not None:
            firm_nav, firm_day_pnl, firm_cum_pnl, as_of_iso, _ = last_good
        stale = True
    else:
        stale = bool(nav_errors)
        # Only remember this as "last good" when nothing is genuinely
        # understated (2026-09-27 council audit follow-up) — an
        # understated compute overwriting a better remembered value
        # would mean a LATER hard failure freezes to the worse number
        # instead of the true last-known-good one. An LKG-substituted-
        # but-correct degradation (errors non-empty, understated empty)
        # is still safe to remember.
        _NAV_LAST_GOOD.update(
            ts=now_ts,
            value=(firm_nav, firm_day_pnl, firm_cum_pnl, as_of_iso, stale),
        )

    result = (firm_nav, firm_day_pnl, firm_cum_pnl, as_of_iso, stale)
    _NAV_CACHE.update(ts=now_ts, value=result)
    return result


# ---------------------------------------------------------------------------
# Controller
# ---------------------------------------------------------------------------

class AuthController(Controller):
    path = "/api/auth"

    @post("/login", guards=[_login_rate_limit])
    async def login(self, data: LoginRequest) -> LoginResponse:
        async with async_session() as session:
            result = await session.execute(
                select(User).where(User.username == data.username)
            )
            user = result.scalar_one_or_none()

        # Single error string for every credential / status failure so an
        # attacker can't enumerate accounts by error wording. Logged
        # internally so the operator can audit if needed.
        AUTH_FAIL = "Invalid credentials or account not available"

        if not user:
            raise HTTPException(status_code=401, detail=AUTH_FAIL)
        if not _check_password(data.password, user.password_hash):
            logger.info(f"Auth: bad password for {data.username!r}")
            raise HTTPException(status_code=401, detail=AUTH_FAIL)
        if user.terminated_at is not None:
            logger.info(f"Auth: terminated account {data.username!r} blocked")
            raise HTTPException(status_code=401, detail=AUTH_FAIL)
        if user.suspended_at is not None:
            logger.info(f"Auth: suspended account {data.username!r} blocked")
            raise HTTPException(status_code=403, detail="Account suspended — contact admin")
        if not user.is_active:
            raise HTTPException(status_code=401, detail=AUTH_FAIL)
        # Admin / designated bypass approval+verification gates so a
        # freshly-seeded admin can log in without going through the
        # email-verify dance.
        is_privileged = user.role in ("admin", "designated")
        if not is_privileged:
            if not user.email_verified:
                raise HTTPException(
                    status_code=403,
                    detail="Email not verified — check your inbox for the verification link",
                )
            if not user.is_approved:
                raise HTTPException(
                    status_code=403, detail="Account pending admin approval",
                )

        token = _make_token(user)
        logger.info(
            f"Auth: login OK {data.username!r} role={user.role} "
            f"tv={user.token_version}"
        )

        # Reset execution mode to LIVE on a privileged sign-in so a prior
        # session's forgotten paper/shadow toggle never silently carries
        # over. Admin/designated only — same privilege boundary admin_guard
        # already enforces on the mode-control endpoints themselves; a
        # trader/risk/partner login must never have this side effect, since
        # those roles can't even see the mode picker. Prod-only — dev
        # doesn't have a `live` mode at all (see execution.py:_DEV_MODES).
        # Local import (not module-level) to avoid introducing a circular
        # import between auth.py and execution.py, matching the local-import
        # convention execution.py's own handlers already use throughout.
        # Best-effort: this must never block a successful login.
        if user.role in ("admin", "designated"):
            try:
                if is_prod_branch():
                    from backend.api.routes.execution import reset_to_live_mode
                    await reset_to_live_mode(reason=f"login by {data.username}")
            except Exception as e:
                logger.warning(f"Auth: reset-to-live-mode on login failed: {e}")

        return LoginResponse(
            access_token=token,
            username=user.username,
            role=user.role,
            display_name=user.display_name,
            must_change_password=bool(user.must_change_password),
        )

    @post("/register", guards=[_register_rate_limit])
    async def register(self, data: RegisterRequest) -> dict:
        # Stronger validation than the original len>=8 check: enforce the
        # password standard from /admin/settings, require a valid email
        # (verification link goes there), and reject weak passwords up
        # front rather than after the DB write succeeds.
        ok, msg = validate_password_standard(data.password)
        if not ok:
            raise HTTPException(status_code=422, detail=msg)
        if not (data.email and validate_email(data.email)):
            raise HTTPException(status_code=422, detail="A valid email is required for registration")

        async with async_session() as session:
            existing = await session.execute(
                select(User).where(User.username == data.username)
            )
            if existing.scalar_one_or_none():
                raise HTTPException(status_code=409, detail="Username already exists")

            user = User(
                username=data.username,
                password_hash=hash_password(data.password),
                # Self-registered users land as 'partner' — read-only
                # aggregate view. Designated promotes them to a real role
                # (trader/risk/admin) after approval.
                role="partner",
                display_name=data.display_name or data.username,
                email=data.email,
                phone=data.phone or None,
                pan=data.pan.upper() if data.pan else None,
                # New self-registered users land:
                #   - is_active=True (so admin can email-verify-then-approve them)
                #   - is_approved=False (admin gate)
                #   - email_verified=False (verify-link gate)
                # Login is blocked on all three failures with a clear message.
                is_active=True,
                is_approved=False,
                email_verified=False,
            )
            session.add(user)
            await session.flush()  # populate user.id for the AuthToken FK
            verify_token = await _issue_auth_token(
                session, user.id, "verify", _VERIFY_TTL_MINUTES,
            )
            await session.commit()
            new_user_id = user.id

        # Seed Default + Markets watchlists for the new partner. Lazy
        # path in /api/watchlist also handles this — eager seeding here
        # just means the user's first /watchlist call returns populated
        # rows immediately instead of triggering an inline seed write.
        from backend.api.routes.watchlist import seed_default_watchlists_for_user
        try:
            await seed_default_watchlists_for_user(new_user_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Auth: watchlist seed failed for {data.username!r}: {exc}", extra=_AUTH_INTERNAL_TAGS)

        # Tagged so `USER_REGISTERED_AGENT` (event_agents.py) can match and
        # deliver a Telegram+ntfy alert — 2026-10 operator-reported gap:
        # this log line previously carried no `extra={"tags":...,
        # "alert_event":...}` at all, so no event agent could ever see
        # it (not a condition-matching failure — nothing to match). The
        # pre-existing direct admin email in
        # `_notify_admins_new_registration()` below is unrelated and
        # unchanged. `extra` built by `_registration_alert_extra()` —
        # the single source of truth this and the golden test both read
        # from — see that function's own docstring.
        logger.info(
            f"Auth: registered {data.username!r} email={data.email!r}",
            extra=_registration_alert_extra(data.username, data.email),
        )

        # Fire emails off the event loop so SMTP latency doesn't block
        # the response. Each helper swallows its own errors internally.
        _dispatch_async(_send_verify_email, user.display_name, user.email, verify_token)
        _dispatch_async(_notify_admins_new_registration, user)

        return {
            "detail": (
                "Account created. Check your email for the verification link, "
                "then wait for an admin to approve your account."
            ),
            "username": user.username,
            "next_step": "verify_email",
        }

    @get("/me", guards=[jwt_guard])
    async def me(self, request: Request) -> UserProfile:
        from backend.api.rbac import caps_for_role
        payload = request.state.token_payload
        role = payload.get("role", "partner")
        return UserProfile(
            username=payload.get("sub", ""),
            role=role,
            display_name=payload.get("display_name", ""),
            contribution=payload.get("contribution", 0),
            caps=caps_for_role(role),
        )

    @get("/whoami")
    async def whoami(self, request: Request) -> UserProfile:
        """Public role + caps endpoint. Unlike /me, requires no JWT —
        anonymous demo sessions get back `role='demo'` with the demo
        capability set. Lets the frontend bootstrap nav / button gates
        without first calling a guarded endpoint and 401'ing. Identity
        fields (username, display_name) are blanked for demo."""
        from backend.api.rbac import (
            caps_for_role, normalise_role,
            resolve_role_from_connection,
        )
        from backend.api.auth_guard import is_authenticated_request
        # Hydrate token_payload only when a real JWT is present —
        # `auth_or_demo_guard` would do this, but /whoami isn't behind
        # any guard so we inline the small check.
        if is_authenticated_request(request):
            from backend.api.routes.auth import verify_token
            token = request.headers.get("Authorization", "") \
                .removeprefix("Bearer ").strip()
            payload = verify_token(token) or {}
            role = normalise_role(payload.get("role"))
            return UserProfile(
                username=payload.get("sub", ""),
                role=role,
                display_name=payload.get("display_name", ""),
                contribution=payload.get("contribution", 0),
                caps=caps_for_role(role),
            )
        # Anonymous — surface as 'demo' (on prod) or 'partner' (dev/no
        # auth at all). On non-prod we don't have a demo mode; return
        # partner caps so dev UIs that build off /whoami don't crash.
        from backend.shared.helpers.utils import is_prod_branch
        role = "demo" if is_prod_branch() else "partner"
        return UserProfile(
            username="", role=role, display_name="", contribution=0,
            caps=caps_for_role(role),
        )

    @post("/logout")
    async def logout(self) -> LogoutResponse:
        return LogoutResponse(detail="Logged out")

    # ------------------------------------------------------------------
    # Impersonation — support sessions for admin / designated.
    # ------------------------------------------------------------------
    # POST /impersonate/{target_username}  → mint a 30-min JWT for the
    #   target user, stamped with imp_by=actor. Permission ladder:
    #     - designated → anyone
    #     - admin      → partners only
    #     - partner    → 401
    # POST /stop-impersonate               → revert. Requires JWT with
    #   imp_by claim; returns a fresh full-TTL JWT for the original
    #   actor.
    # Every event written to impersonation_events for audit.

    @post("/impersonate/{target_username:str}", guards=[jwt_guard])
    async def impersonate(self, target_username: str, request: Request) -> LoginResponse:
        payload = getattr(request.state, "token_payload", {}) or {}
        actor_username = str(payload.get("sub", "")).strip()
        actor_role     = str(payload.get("role", "")).strip()
        already_impersonating = bool(payload.get("imp_by"))

        # Slice Q — align gate with RBAC matrix.
        # CAPS["impersonate"] = frozenset({"designated"}) — only the firm
        # owner may impersonate. The previous inline check also admitted
        # "admin" (operational support), which diverged from the matrix.
        # The "admin can impersonate partners only" admin_partner_ok path
        # is intentionally removed: operational admins have no business
        # need to assume an LP's identity, and the matrix never granted it.
        if actor_role != "designated":
            raise HTTPException(status_code=403, detail="Only designated can impersonate")
        if already_impersonating:
            # Disallow nested impersonation — end the current one first.
            raise HTTPException(status_code=409, detail="Already in an impersonation session — stop the current one first")
        if target_username == actor_username:
            raise HTTPException(status_code=422, detail="Cannot impersonate yourself")

        async with async_session() as session:
            target = (await session.execute(
                select(User).where(User.username == target_username)
            )).scalar_one_or_none()
            if not target:
                raise HTTPException(status_code=404, detail="Target user not found")
            if target.terminated_at is not None or not target.is_active:
                raise HTTPException(status_code=400, detail="Target user is terminated / inactive")
            if target.suspended_at is not None:
                raise HTTPException(status_code=400, detail="Target user is suspended")

            # Audit row first — if token mint fails, we still have the
            # attempt logged. ended_at left NULL; will be filled by
            # /stop-impersonate or post-hoc expiry sweep.
            ev = ImpersonationEvent(
                actor_username=actor_username, actor_role_at_time=actor_role,
                target_username=target.username, target_role_at_time=target.role,
            )
            session.add(ev)
            await session.commit()
            logger.warning(
                f"IMPERSONATE start: actor={actor_username!r} ({actor_role}) "
                f"→ target={target.username!r} ({target.role}) event_id={ev.id}",
                extra=_AUTH_INTERNAL_TAGS,
            )

            token = _make_token(target, imp_by=actor_username, ttl_seconds=_IMPERSONATE_TTL_SECONDS)
            return LoginResponse(
                access_token=token, username=target.username, role=target.role,
                display_name=target.display_name or "",
                must_change_password=False,
            )

    @post("/stop-impersonate", guards=[jwt_guard])
    async def stop_impersonate(self, request: Request) -> LoginResponse:
        payload = getattr(request.state, "token_payload", {}) or {}
        imp_by = str(payload.get("imp_by", "")).strip()
        target_username = str(payload.get("sub", "")).strip()
        if not imp_by:
            raise HTTPException(status_code=400, detail="Not an impersonation session")

        async with async_session() as session:
            # Close out the most recent open audit row.
            from sqlalchemy import update
            await session.execute(
                update(ImpersonationEvent)
                .where(
                    ImpersonationEvent.actor_username == imp_by,
                    ImpersonationEvent.target_username == target_username,
                    ImpersonationEvent.ended_at.is_(None),
                )
                .values(ended_at=datetime.now(timezone.utc), end_reason="stopped")
            )
            await session.commit()

            actor = (await session.execute(
                select(User).where(User.username == imp_by)
            )).scalar_one_or_none()
            if not actor:
                raise HTTPException(status_code=404, detail="Original actor not found")
            logger.warning(
                f"IMPERSONATE end: actor={imp_by!r} ← target={target_username!r}",
                extra=_AUTH_INTERNAL_TAGS,
            )
            new_token = _make_token(actor)
            return LoginResponse(
                access_token=new_token, username=actor.username, role=actor.role,
                display_name=actor.display_name or "",
                must_change_password=False,
            )

    # ------------------------------------------------------------------
    # Email verification + password reset
    # ------------------------------------------------------------------

    @get("/verify-email", guards=[_verify_email_rate_limit])
    async def verify_email(self, token: str = "") -> Redirect:
        """Click-target for the email verification link.

        Atomic consume — a single conditional UPDATE marks the token used
        only if it's still un-used and not expired. Two parallel clicks
        on the same link can't both succeed (TOCTOU-safe).
        """
        if not token:
            return Redirect(path="/signin?verified=0")
        now = datetime.now(timezone.utc)
        async with async_session() as session:
            result = await session.execute(
                update(AuthToken)
                .where(
                    AuthToken.token == token,
                    AuthToken.purpose == "verify",
                    AuthToken.used_at.is_(None),
                    AuthToken.expires_at > now,
                )
                .values(used_at=now)
                .returning(AuthToken.user_id)
            )
            row = result.first()
            if not row:
                return Redirect(path="/signin?verified=0")
            user = await session.get(User, row[0])
            if not user:
                return Redirect(path="/signin?verified=0")
            user.email_verified = True
            await session.commit()
        logger.info(f"Auth: verified email for {user.username!r}")
        return Redirect(path="/signin?verified=1")

    @post("/forgot-password", guards=[_forgot_pw_rate_limit])
    async def forgot_password(self, data: ForgotPasswordRequest) -> dict:
        """Always returns 200 with the same message — prevents account
        enumeration. The email send is dispatched off the event loop so
        the response time is identical for hit + miss (closes the
        timing side-channel that the earlier dummy-hash pad only
        crudely approximated)."""
        ident = (data.identifier or "").strip()
        if not ident:
            raise HTTPException(status_code=422, detail="Username or email required")
        async with async_session() as session:
            result = await session.execute(
                select(User).where(or_(User.username == ident, User.email == ident))
            )
            user = result.scalar_one_or_none()
            if user and user.is_active and user.terminated_at is None:
                tok = await _issue_auth_token(
                    session, user.id, "reset", _RESET_TTL_MINUTES,
                )
                await session.commit()
                _dispatch_async(_send_reset_email, user.display_name, user.email or "", tok)
                logger.info(f"Auth: reset link issued for {user.username!r}")
            elif user:
                logger.info(
                    f"Auth: reset suppressed for inactive/terminated "
                    f"user {user.username!r}"
                )
            else:
                logger.info(f"Auth: reset for unknown identifier {ident!r}")
        return {"detail": "If the account exists, a reset link has been emailed."}

    @post("/reset-password", guards=[_reset_pw_rate_limit])
    async def reset_password(self, data: ResetPasswordRequest) -> dict:
        """Atomic consume — single conditional UPDATE on auth_tokens marks
        the token used only if it's still un-used + not expired. After
        that the password is set and `token_version` is bumped so the
        next request from any device with an old JWT gets bounced by
        jwt_guard."""
        ok, msg = validate_password_standard(data.password)
        if not ok:
            raise HTTPException(status_code=422, detail=msg)
        now = datetime.now(timezone.utc)
        async with async_session() as session:
            result = await session.execute(
                update(AuthToken)
                .where(
                    AuthToken.token == data.token,
                    AuthToken.purpose == "reset",
                    AuthToken.used_at.is_(None),
                    AuthToken.expires_at > now,
                )
                .values(used_at=now)
                .returning(AuthToken.user_id)
            )
            row = result.first()
            if not row:
                raise HTTPException(status_code=400, detail="Reset link is invalid or expired")
            user = await session.get(User, row[0])
            if not user or not user.is_active or user.terminated_at is not None:
                raise HTTPException(status_code=400, detail="Reset link is invalid or expired")
            user.password_hash = hash_password(data.password)
            user.token_version = (user.token_version or 1) + 1
            await session.commit()
        logger.info(f"Auth: password reset for {user.username!r}")
        return {"detail": "Password reset. Sign in with your new password."}

    @post("/change-password", guards=[jwt_guard])
    async def change_password(self, data: ChangePasswordRequest, request: Request) -> LoginResponse:
        """Force-change-password endpoint used after an admin reset.

        The user is authenticated via the JWT they got from /login —
        and that JWT is THE ONLY thing they can do while the
        must_change_password flag is set (auth_guard rejects every
        other path). This endpoint:
          1. Validates the new password against the standard.
          2. Hashes + writes it.
          3. Clears must_change_password.
          4. Bumps token_version so any other device the user might
             have left signed in gets bounced.
          5. Mints a fresh JWT carrying the new tv and returns it,
             so the client can replace the now-invalid one in
             sessionStorage and continue.
        """
        ok, msg = validate_password_standard(data.password)
        if not ok:
            raise HTTPException(status_code=422, detail=msg)
        sub = (getattr(request.state, "token_payload", {}) or {}).get("sub", "")
        async with async_session() as session:
            result = await session.execute(select(User).where(User.username == sub))
            user = result.scalar_one_or_none()
            if not user:
                raise HTTPException(status_code=404, detail="User not found")
            user.password_hash         = hash_password(data.password)
            user.must_change_password  = False
            user.token_version         = (user.token_version or 1) + 1
            await session.commit()
        new_token = _make_token(user)
        logger.info(f"Auth: change_password completed for {user.username!r}")
        return LoginResponse(
            access_token=new_token,
            username=user.username,
            role=user.role,
            display_name=user.display_name,
            must_change_password=False,
        )

    # ------------------------------------------------------------------
    # NAV slice — operator's share of the firm's current portfolio
    # ------------------------------------------------------------------

    @get("/firm-nav")
    async def get_firm_nav_public(self) -> dict:
        """Public, unauthenticated firm-aggregate NAV.

        Returns only firm-level figures (no slices, no partner count,
        no role info). Cached behind _compute_firm_nav's 30 s memo so
        repeated polls don't hammer the broker. Used by NavCard on the
        public /performance page so investors can see the live firm
        NAV without signing in. Designated/admin operators get the
        same numbers plus their share via the authenticated /me/nav.

        `stale=True` signals a degraded computation (broker outage /
        unexpected failure) — the figures are the last-known-good
        values, not necessarily this instant's true numbers. Never
        leak raw account codes on this unauthenticated endpoint; the
        boolean is the full signal (see CLAUDE.md "Staleness indicator
        freeze rule")."""
        firm_nav, firm_day_pnl, firm_cum_pnl, as_of, stale = await _compute_firm_nav()
        return {
            "firm_nav":     round(firm_nav,     2),
            "firm_day_pnl": round(firm_day_pnl, 2),
            "firm_cum_pnl": round(firm_cum_pnl, 2),
            "as_of":        as_of,
            "stale":        stale,
        }

    @get("/me/nav", guards=[jwt_guard])
    async def get_my_nav(self, request: Request) -> dict:
        """Return the operator's share of the firm's current NAV + P&L.

        Pulls live figures from the most-recent _intraday_equity deque
        point (populated every ~5 min by the background task). Falls
        back to a one-shot synchronous broker fetch off-hours or when
        the deque is empty. Swallows broker errors and returns 0s with
        a warning log so the frontend never hard-errors.

        Response keys:
          role / share_pct / contribution / share_nav / share_day_pnl /
          share_cum_pnl / as_of
          (designated + admin only) firm_nav / firm_day_pnl /
          firm_cum_pnl / partner_count
        """
        payload  = request.state.token_payload
        username = payload.get("sub", "")

        async with async_session() as session:
            result = await session.execute(
                select(User.role, User.share_pct, User.contribution)
                .where(User.username == username)
            )
            row = result.first()

        if not row:
            raise HTTPException(status_code=404, detail="User not found")

        role: str         = row.role or "partner"
        share_pct: float  = float(row.share_pct or 0.0)
        contribution: float = float(row.contribution or 0.0)

        firm_nav, firm_day_pnl, firm_cum_pnl, as_of, stale = await _compute_firm_nav()

        share_nav     = firm_nav      * share_pct / 100
        share_day_pnl = firm_day_pnl  * share_pct / 100
        share_cum_pnl = firm_cum_pnl  * share_pct / 100

        resp: dict = {
            "role":           role,
            "share_pct":      share_pct,
            "contribution":   contribution,
            "share_nav":      round(share_nav,     2),
            "share_day_pnl":  round(share_day_pnl, 2),
            "share_cum_pnl":  round(share_cum_pnl, 2),
            "as_of":          as_of,
            "stale":          stale,
        }

        # Designated + admin see firm-level figures + partner count
        if role in ("admin", "designated"):
            async with async_session() as session:
                cnt_result = await session.execute(
                    select(func.count()).select_from(User).where(
                        User.role.in_(["partner", "designated"]),
                        User.share_pct > 0,
                        User.is_active.is_(True),
                    )
                )
                partner_count = cnt_result.scalar_one() or 0

            resp["firm_nav"]       = round(firm_nav,     2)
            resp["firm_day_pnl"]   = round(firm_day_pnl, 2)
            resp["firm_cum_pnl"]   = round(firm_cum_pnl, 2)
            resp["partner_count"]  = partner_count

        logger.info(
            f"Auth /me/nav: {username!r} role={role} share_pct={share_pct} "
            f"share_nav={share_nav:.0f}"
        )
        return resp
