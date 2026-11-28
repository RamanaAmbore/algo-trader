"""POST /api/derivatives/payoff-clip — server-side rendered MP4 showing
the real history of a single underlying's F&O book, one frame per
genuine position-state change (trade / settlement / devolvement), for
one account.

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
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import mask_account

logger = get_logger(__name__)


class PayoffClipRequest(msgspec.Struct):
    underlying: str
    account: str
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    # Always true per the operator's own instruction (any real position
    # change, including a position now fully closed, is in scope) —
    # kept as an explicit field for clarity and for tests, not because
    # the backend currently has a "closed-only-exclude" code path.
    include_closed: bool = True


async def _resolve_account_scope(request: Request, requested_account: str) -> str:
    """Resolve `requested_account` (RAW *or* masked form — a non-admin
    caller's own frontend only ever has the masked form, since every
    other read surface masks account codes before they reach the
    browser) to the real raw account code, then enforce RBAC.

    Returns the raw account code. Raises `HTTPException(403)` for any
    account the caller may not see, including an account string that
    doesn't resolve to anything at all — deliberately the same status
    for "unknown" and "not authorised" so this endpoint never confirms
    or denies the existence of an account code to an unauthorised
    caller.
    """
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import BrokerAccount

    wanted = (requested_account or "").strip().upper()
    if not wanted:
        raise HTTPException(status_code=422, detail="account is required")

    async with async_session() as session:
        rows = (await session.execute(select(BrokerAccount.account))).all()
    roster = [r[0] for r in rows]

    raw_account: Optional[str] = None
    for a in roster:
        # mask_account isn't idempotent (masking an already-masked code
        # yields garbage) — only ever mask the RAW roster entry, never
        # the caller-supplied string, when testing for a masked match.
        if a.upper() == wanted or mask_account(a).upper() == wanted:
            raw_account = a
            break
    if raw_account is None:
        raise HTTPException(status_code=403, detail="Account not recognised or not authorised")

    role = resolve_role_from_connection(request)
    if role not in CAPS["view_derivatives"]:
        raise HTTPException(status_code=403, detail="Not authorised to view derivatives analytics")
    if role == "trader":
        allowed, _ = await user_scope_for_connection(request)
        allowed_set = {str(a).upper() for a in (allowed or [])}
        if raw_account.upper() not in allowed_set:
            raise HTTPException(status_code=403, detail="Account not in your assigned scope")

    return raw_account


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
        """Build and return a short MP4 of this underlying/account's real
        position-change history. See module + `payoff_clip.py` docstrings.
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

        raw_account = await _resolve_account_scope(request, data.account)
        masked_account = mask_account(raw_account)

        try:
            frames = await reconstruct_position_timeline(
                raw_account, underlying, data.start_date, data.end_date,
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
            curve = render_frame_curve(fr.legs)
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

        filename = f"payoff-clip-{underlying.lower()}.mp4"
        return Response(
            content=video_bytes,
            media_type="video/mp4",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )
