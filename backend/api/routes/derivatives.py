"""POST /api/derivatives/payoff-clip — server-side rendered MP4 showing
the real history of a single underlying's F&O book, one frame per
genuine position-state change (trade / settlement / devolvement),
combined across one OR MORE accounts into one curve per frame.

Auth: strict JWT (`jwt_guard` — no anonymous/demo session, unlike
`OptionsController`'s `auth_or_demo_guard`), plus the same horizontal
RBAC account-scoping `/api/positions` uses (`backend.api.rbac`): a
trader only sees their own `assigned_accounts`; every other eligible
role sees any account. `admin` and `partner` are excluded by the
`view_derivatives` capability itself (same matrix `/api/options`
already reads from).

See `backend/api/algo/payoff_clip.py` for the reconstruction + render
pipeline and the design rationale.
"""
from __future__ import annotations

import asyncio
from datetime import date
from typing import Optional

import msgspec
from litestar import Controller, Request, Response, post
from litestar.exceptions import HTTPException

from backend.api.auth_guard import jwt_guard
from backend.api.rbac import CAPS, resolve_role_from_connection, user_scope_for_connection
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import mask_account

logger = get_logger(__name__)


class PayoffClipRequest(msgspec.Struct):
    underlying: str
    accounts: list[str]
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    # Always true per the operator's own instruction (any real position
    # change, including a position now fully closed, is in scope) —
    # kept as an explicit field for clarity and for tests, not because
    # the backend currently has a "closed-only-exclude" code path.
    include_closed: bool = True


async def _resolve_accounts_scope(request: Request, requested_accounts: list[str]) -> list[str]:
    """Resolve EVERY entry of `requested_accounts` (RAW *or* masked form
    — a non-admin caller's own frontend only ever has the masked form,
    since every other read surface masks account codes before they
    reach the browser) to its real raw account code, then enforce RBAC
    on EACH ONE.

    Fails CLOSED on the WHOLE request: if even one requested account
    doesn't resolve or isn't in the caller's scope, the entire call
    raises `HTTPException(403)` — this never silently drops the
    unauthorised/unrecognised entry and proceeds with the rest, which
    could produce a misleadingly incomplete clip with no indication any
    data is missing. "Unknown" and "not authorised" both map to the
    same 403, exactly as the single-account version did, so this
    endpoint never confirms or denies the existence of an account code
    to an unauthorised caller.

    Returns the deduped list of raw account codes (deduped AFTER
    resolution, so a request that names the same account once in raw
    form and once in masked form still collapses to one entry).

    An exact RAW match is tried first and is never ambiguous (account
    codes are unique by construction). A caller-supplied MASKED string
    is matched against `mask_account()` of every roster entry; if that
    yields anything other than EXACTLY one match, the whole request
    fails closed with the same 403 as an unrecognised account — never
    "whichever roster entry happened to iterate first." Resolving to
    the first match on an ambiguous masked collision could silently
    pick the WRONG real account, or (if a second request entry
    resolves to that same first match) silently collapse two genuinely
    different accounts the caller meant to see into one via the dedup
    below — contradicting this function's own "never silently drop"
    guarantee above.
    """
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import BrokerAccount

    raw_list = list(requested_accounts or [])
    if not raw_list:
        raise HTTPException(status_code=422, detail="accounts is required")

    # Capability check runs ONCE, before any DB roster lookup — a role
    # with no derivatives-view capability at all is rejected regardless
    # of whether any of the requested accounts would otherwise resolve.
    role = resolve_role_from_connection(request)
    if role not in CAPS["view_derivatives"]:
        raise HTTPException(status_code=403, detail="Not authorised to view derivatives analytics")

    async with async_session() as session:
        rows = (await session.execute(select(BrokerAccount.account))).all()
    roster = [r[0] for r in rows]

    # Trader horizontal scope is resolved ONCE and reused for every
    # requested account, never re-fetched per account.
    allowed_set: Optional[set] = None
    if role == "trader":
        allowed, _ = await user_scope_for_connection(request)
        allowed_set = {str(a).upper() for a in (allowed or [])}

    raw_accounts: list[str] = []
    for requested in raw_list:
        wanted = (requested or "").strip().upper()
        if not wanted:
            raise HTTPException(status_code=403, detail="Account not recognised or not authorised")

        exact_matches = [a for a in roster if a.upper() == wanted]
        if exact_matches:
            # Raw account codes are unique by construction (DB-backed
            # roster) — an exact raw match is never ambiguous, so it is
            # always tried first and short-circuits the masked check.
            raw_account = exact_matches[0]
        else:
            # mask_account isn't idempotent (masking an already-masked
            # code yields garbage) — only ever mask the RAW roster
            # entry, never the caller-supplied string, when testing
            # for a masked match.
            masked_matches = [a for a in roster if mask_account(a).upper() == wanted]
            if len(masked_matches) != 1:
                # Zero matches: genuinely unknown/not authorised — same
                # 403 as before. More than one match: an AMBIGUOUS
                # masked-form collision — see this function's own
                # docstring for why that must fail the WHOLE request
                # closed rather than ever guess which real account the
                # caller meant.
                raise HTTPException(
                    status_code=403, detail="Account not recognised or not authorised",
                )
            raw_account = masked_matches[0]

        if allowed_set is not None and raw_account.upper() not in allowed_set:
            raise HTTPException(status_code=403, detail="Account not in your assigned scope")
        raw_accounts.append(raw_account)

    return sorted(set(raw_accounts))


class DerivativesController(Controller):
    path = "/api/derivatives"
    # Strict JWT only — never `auth_or_demo_guard`. This endpoint renders
    # and returns a real account's real trade history as a downloadable
    # video; an anonymous demo session must never reach it. (`view_derivatives`
    # happens to include "demo" in its role set for the read-only analytics
    # endpoints on OptionsController — deliberately NOT reused here as the
    # route guard for that reason; it's still used below as the capability
    # the caller's REAL role must carry, since jwt_guard already guarantees
    # a real, non-demo role in request state.)
    guards = [jwt_guard]

    @post("/payoff-clip")
    async def payoff_clip(self, request: Request, data: PayoffClipRequest) -> Response:
        """Build and return a short MP4 of this underlying's real
        position-change history, combined across every requested account.
        See module + `payoff_clip.py` docstrings.
        """
        from backend.api.algo.payoff_clip import (
            FrameCapExceeded,
            MAX_FRAMES,
            RENDER_SEMAPHORE,
            generate_clip_video,
            reconstruct_position_timeline,
            render_frame_curve,
        )

        underlying = (data.underlying or "").strip().upper()
        if not underlying:
            raise HTTPException(status_code=422, detail="underlying is required")
        if data.start_date and data.end_date and data.start_date > data.end_date:
            raise HTTPException(status_code=422, detail="start_date must not be after end_date")

        raw_accounts = await _resolve_accounts_scope(request, data.accounts)
        # Joined display label for the clip's title — one string, built
        # here so `generate_clip_video()` / `_build_frame_figure()` never
        # need to know there's more than one account (their signature
        # stays `masked_account: str`, unchanged).
        masked_account = ", ".join(sorted(mask_account(a) for a in raw_accounts))

        try:
            frames = await reconstruct_position_timeline(
                raw_accounts, underlying, data.start_date, data.end_date,
            )
        except FrameCapExceeded as e:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"This date range would produce {e.count} frames "
                    f"(cap is {MAX_FRAMES}) — narrow the date range."
                ),
            )
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))

        if not frames:
            raise HTTPException(
                status_code=404,
                detail="No position-change events found for this underlying/account/date range.",
            )

        payloads = []
        for fr in frames:
            # `fr.changed_legs` is the (almost always single) leg that
            # actually caused THIS frame's transition -- see
            # `TimelineFrame.changed_legs`'s own docstring. The curve
            # itself is still built from `fr.legs` (the FULL combined
            # book), only the position-overlay display narrows to what
            # changed. `render_frame_curve()` masks it before it ever
            # reaches `_build_frame_figure()` -- the raw account never
            # passes through this route.
            curve = render_frame_curve(
                fr.legs, changed_legs=fr.changed_legs,
                entry_spot=fr.entry_spot, order_overlay=fr.order_overlay,
            )
            if curve is None:
                continue
            curve["as_of"] = fr.as_of.isoformat()
            curve["event_type"] = fr.event_type
            payloads.append(curve)

        if not payloads:
            raise HTTPException(
                status_code=404,
                detail="No renderable F&O leg state found for this underlying/account/date range.",
            )

        async with RENDER_SEMAPHORE:
            try:
                video_bytes = await asyncio.to_thread(
                    generate_clip_video, payloads,
                    masked_account=masked_account, underlying=underlying,
                )
            except Exception as e:
                logger.error(f"[PAYOFF-CLIP] render failed for {masked_account}/{underlying}: {e}")
                raise HTTPException(status_code=500, detail="Clip rendering failed")

        # 2026-12-04 (operator): "ramboq_" + underlying + "_clip_" + timestamp
        # — mirrors the screen-recording clip's own stamp format
        # (YYYY-MM-DD-HHMMSS, IST) so both downloads share one naming
        # convention, distinguished by their own prefixes
        # (ramboq_vid_clip_ vs ramboq_<underlying>_clip_).
        _stamp = timestamp_indian().strftime("%Y-%m-%d-%H%M%S")
        filename = f"ramboq_{underlying.lower()}_clip_{_stamp}.mp4"
        return Response(
            content=video_bytes,
            media_type="video/mp4",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )
