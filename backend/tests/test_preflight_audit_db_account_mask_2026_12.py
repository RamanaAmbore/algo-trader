"""
2026-12 real-money audit follow-up — THREE more account-masking leaks in
the preflight / audit / DB-error paths, flagged (but explicitly left
out of scope) by the agent that shipped `4f3160f0a` / `7466d1f60` /
`70a8959de` earlier this session.

1. `_ticket_run_preflight`'s HTTP 503 (`orders_place.py`) — built
   `detail=f"Preflight check failed: {str(_pf_err)[:240]} — ..."` from
   the raw exception text. `run_preflight()`'s own docstring claims it
   "never raises" in normal operation, but `_preflight_build_basket_orders`
   calls `broker.normalise_qty()` → `RemoteBroker.translate_qty()` →
   `self._call("translate_qty", ...)` with NO try/except around the
   primary leg — so a conn_service RPC failure there propagates an
   exception shaped exactly like `RemoteBroker._call()`'s own raw-account
   text (`f"{self._account}.{method} failed: ..."`) straight up through
   `run_preflight()` into this handler's `except Exception as _pf_err`.

2. `_opp_paper_persist_row`'s HTTP 500 (`orders_place.py`) — built
   `detail=f"DB write failed: {e}"` from the raw DB exception. SQLAlchemy's
   `create_async_engine(...)` in `backend/api/database.py` does NOT set
   `hide_parameters=True`, so a `DBAPIError`'s default `__str__()` can
   echo bound statement parameters — including the `account` column
   value — directly into `str(e)`.

3. `_ticket_record_preflight_block`'s persisted audit-log summary
   (`orders_place.py`) — `write_audit_event(..., summary=f"... acct=
   {account}")` writes the RAW account code straight into the `audit_log`
   table, the same persisted-data leak class already fixed for
   `agent_events` in commit `70a8959de`.

A FOURTH item considered in the same review —
`_ticket_validate_account`'s "Unknown account: {account}." message — is
confirmed NOT a leak: `account` there is the caller's own raw,
unregistered `data.account` input, echoed back verbatim; there is no
registered secret to protect. Left unmasked intentionally, no test
needed (asserted by inspection in this module's docstring only).
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.shared.helpers import utils as utils_mod
from backend.shared.helpers.utils import mask_account, register_accounts

_RAW_ACCOUNT = "ZG0790"


def _ticket_data_stub(**overrides):
    base = dict(
        exchange="NFO", product="NRML", price=100.0, variety="regular",
        source="ticket", intent=None, order_type="LIMIT",
        strategy_id=None, target_pct=None, chase=False,
        chase_aggressiveness=None,
    )
    base.update(overrides)
    return MagicMock(**base)


@pytest.fixture(autouse=True)
def _isolate_account_registry(monkeypatch):
    """`register_accounts()` mutates a process-global registry — save and
    restore it so this file's deterministic mask doesn't leak into other
    test modules."""
    saved = dict(utils_mod._REGISTRY)
    register_accounts([_RAW_ACCOUNT])
    yield
    utils_mod._REGISTRY = saved


class TestTicketRunPreflightAccountMasking:
    """Leak #1 — `_ticket_run_preflight`'s HTTP 503."""

    @pytest.mark.asyncio
    async def test_remote_broker_shaped_exception_never_leaks_raw_account(self):
        from backend.api.routes import orders_place as m

        raw_exc = RuntimeError(
            f"{_RAW_ACCOUNT}.translate_qty failed: conn_service rejected"
        )

        with patch(
            "backend.api.algo.actions.run_preflight",
            new=AsyncMock(side_effect=raw_exc),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await m._ticket_run_preflight(
                    _ticket_data_stub(), _RAW_ACCOUNT, "NIFTY26OCTFUT",
                    "BUY", 50,
                )

        assert exc_info.value.status_code == 503
        detail = str(exc_info.value.detail)
        assert _RAW_ACCOUNT not in detail, (
            f"raw broker account code leaked into the preflight 503 "
            f"response: {detail!r}"
        )
        assert mask_account(_RAW_ACCOUNT) in detail

    @pytest.mark.asyncio
    async def test_conn_service_unreachable_shaped_exception_also_masked(self):
        from backend.api.routes import orders_place as m

        raw_exc = RuntimeError(
            f"conn_service unreachable for {_RAW_ACCOUNT}.translate_qty: "
            "timed out"
        )

        with patch(
            "backend.api.algo.actions.run_preflight",
            new=AsyncMock(side_effect=raw_exc),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await m._ticket_run_preflight(
                    _ticket_data_stub(), _RAW_ACCOUNT, "NIFTY26OCTFUT",
                    "SELL", 50,
                )

        detail = str(exc_info.value.detail)
        assert _RAW_ACCOUNT not in detail
        assert mask_account(_RAW_ACCOUNT) in detail

    @pytest.mark.asyncio
    async def test_message_without_account_code_passes_through_unchanged(self):
        """A message carrying no account-shaped token is not mangled by
        the mask pass, and still reaches the response."""
        from backend.api.routes import orders_place as m

        raw_exc = RuntimeError("broker temporarily unreachable")

        with patch(
            "backend.api.algo.actions.run_preflight",
            new=AsyncMock(side_effect=raw_exc),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await m._ticket_run_preflight(
                    _ticket_data_stub(), _RAW_ACCOUNT, "NIFTY26OCTFUT",
                    "BUY", 50,
                )

        detail = str(exc_info.value.detail)
        assert "broker temporarily unreachable" in detail


class TestPaperPersistRowDbErrorAccountMasking:
    """Leak #2 — `_opp_paper_persist_row`'s HTTP 500 DB-write-failure
    detail. Simulates a SQLAlchemy-style `DBAPIError.__str__()` that
    echoes the bound `account` parameter back into the exception text
    (the real-world shape when `hide_parameters` is not set — confirmed
    unset in `backend/api/database.py`)."""

    @pytest.mark.asyncio
    async def test_db_write_failure_never_leaks_raw_account(self):
        from backend.api.routes import orders_place as m

        raw_exc = RuntimeError(
            "(sqlite3.IntegrityError) NOT NULL constraint failed "
            f"[SQL: INSERT INTO algo_orders ...] [parameters: "
            f"('{_RAW_ACCOUNT}', 'NIFTY26OCTFUT', ...)]"
        )

        class _FakeSession:
            def add(self, row):
                pass

            async def commit(self):
                raise raw_exc

        @asynccontextmanager
        async def _fake_async_session():
            yield _FakeSession()

        data = _ticket_data_stub()
        request = MagicMock()
        request.scope = {"state": {}}

        with patch(
            "backend.api.database.async_session",
            new=_fake_async_session,
        ), patch(
            "backend.api.algo.agent_engine.get_agent_id_by_slug",
            new=AsyncMock(return_value=None),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await m._opp_paper_persist_row(
                    data, request, _RAW_ACCOUNT, "NIFTY26OCTFUT", "BUY", 50,
                )

        assert exc_info.value.status_code == 500
        detail = str(exc_info.value.detail)
        assert _RAW_ACCOUNT not in detail, (
            f"raw broker account code leaked into the paper-ticket DB "
            f"write-failure response: {detail!r}"
        )
        assert mask_account(_RAW_ACCOUNT) in detail

    @pytest.mark.asyncio
    async def test_message_without_account_code_passes_through_unchanged(self):
        from backend.api.routes import orders_place as m

        raw_exc = RuntimeError("database is locked")

        class _FakeSession:
            def add(self, row):
                pass

            async def commit(self):
                raise raw_exc

        @asynccontextmanager
        async def _fake_async_session():
            yield _FakeSession()

        data = _ticket_data_stub()
        request = MagicMock()
        request.scope = {"state": {}}

        with patch(
            "backend.api.database.async_session",
            new=_fake_async_session,
        ), patch(
            "backend.api.algo.agent_engine.get_agent_id_by_slug",
            new=AsyncMock(return_value=None),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await m._opp_paper_persist_row(
                    data, request, _RAW_ACCOUNT, "NIFTY26OCTFUT", "BUY", 50,
                )

        detail = str(exc_info.value.detail)
        assert "database is locked" in detail


class TestPreflightBlockAuditSummaryAccountMasking:
    """Leak #3 — `_ticket_record_preflight_block`'s persisted
    `write_audit_event(summary=...)` call embeds the raw account code
    into the `audit_log` table (persisted data, not an HTTP response —
    same class as the `agent_events` leak fixed in `70a8959de`)."""

    @pytest.mark.asyncio
    async def test_audit_summary_never_leaks_raw_account(self):
        from backend.api.routes import orders_place as m

        class _FakeRow:
            id = 123

        class _FakeSession:
            def add(self, row):
                pass

            async def commit(self):
                pass

        @asynccontextmanager
        async def _fake_async_session():
            yield _FakeSession()

        pf = {
            "blocked": [
                {"code": "MARGIN_SHORTFALL", "reason": "insufficient funds"},
            ],
            "diagnostics": {},
        }
        data = _ticket_data_stub()

        captured = {}

        def _fake_write_audit_event(**kwargs):
            captured.update(kwargs)

        with patch(
            "backend.api.database.async_session",
            new=_fake_async_session,
        ), patch(
            "backend.api.models.AlgoOrder",
            new=lambda **kw: _FakeRow(),
        ), patch(
            "backend.api.algo.agent_engine.get_agent_id_by_slug",
            new=AsyncMock(return_value=None),
        ), patch(
            "backend.api.algo.order_events.write_event",
            new=AsyncMock(),
        ), patch(
            "backend.api.audit.write_audit_event",
            new=_fake_write_audit_event,
        ):
            await m._ticket_record_preflight_block(
                data, _RAW_ACCOUNT, "NIFTY26OCTFUT", "BUY", 50, pf,
            )

        assert captured, "write_audit_event was never called"
        summary = captured.get("summary", "")
        assert _RAW_ACCOUNT not in summary, (
            f"raw broker account code leaked into the persisted audit_log "
            f"summary: {summary!r}"
        )
        assert mask_account(_RAW_ACCOUNT) in summary


class TestUnknownAccountMessageLeftUnmasked:
    """Confirms item #5 from the task — `_ticket_validate_account`'s
    "Unknown account: {account}." message echoes the CALLER'S OWN raw
    input (not a registered account's secret code), so it is correctly
    left unmasked. Not a leak; no fix applied."""

    def test_account_param_is_the_raw_caller_input(self):
        from backend.api.routes import orders_place as m
        import inspect

        src = inspect.getsource(m._ticket_validate_account)
        # The function's `account` local is assigned directly from
        # `data.account` — never resolved via a registry/lookup — so it
        # is exactly what the client itself sent, nothing more.
        assert 'account = (data.account or "").strip()' in src
        assert "Unknown account: {account}" in src


class TestPreflightCheckMarginLegErrorAccountMasking:
    """2026-12 follow-up — a FOURTH leak in this same chain, flagged (but
    explicitly left out of scope) by the agent that fixed the three
    items above.

    `_preflight_check_margin`'s NON-exception leg-error path (when
    `bm_res` is a real Dhan/Groww `basket_order_margins` return value
    carrying a per-leg `error` string, as opposed to the
    `_pf_mark_margin_inconclusive_for_raised_exception` sibling just
    below it, which handles the case where the basket-margin CALL
    ITSELF raised) had no masking call at all before assigning
    `diag["margin_check_inconclusive"]` — which this function's own
    docstring says "surfaces into the HTTP preflight response". A Dhan
    error string can carry a numeric `client_id` (see CLAUDE.md's
    "numeric Dhan client_id" masking-campaign entry)."""

    @pytest.mark.asyncio
    async def test_leg_error_text_never_leaks_raw_account(self):
        from backend.api.algo.actions_preflight import _preflight_check_margin

        bm_res = [{
            "total": 0.0,
            "error": (
                f"{_RAW_ACCOUNT}.get_order_margin_details failed: "
                f"unexpected keyword argument 'trading_symbol'"
            ),
            "raw": None,
        }]

        new_blockers, diag = await _preflight_check_margin(
            bm_res, ({}, None), "equity", _RAW_ACCOUNT, "NIFTY26OCTFUT",
            50, None,
        )

        assert new_blockers == []
        inconclusive = diag.get("margin_check_inconclusive") or ""
        assert _RAW_ACCOUNT not in inconclusive, (
            f"raw broker account code leaked into "
            f"diag['margin_check_inconclusive']: {inconclusive!r}"
        )
        assert mask_account(_RAW_ACCOUNT) in inconclusive

    @pytest.mark.asyncio
    async def test_message_without_account_code_passes_through_unchanged(self):
        """A leg error carrying no account-shaped token is not mangled
        by the mask pass, and still reaches the diagnostics dict."""
        from backend.api.algo.actions_preflight import _preflight_check_margin

        bm_res = [{
            "total": 0.0,
            "error": "unexpected keyword argument 'trading_symbol'",
            "raw": None,
        }]

        _new_blockers, diag = await _preflight_check_margin(
            bm_res, ({}, None), "equity", _RAW_ACCOUNT, "NIFTY26OCTFUT",
            50, None,
        )

        inconclusive = diag.get("margin_check_inconclusive") or ""
        assert "unexpected keyword argument 'trading_symbol'" in inconclusive
