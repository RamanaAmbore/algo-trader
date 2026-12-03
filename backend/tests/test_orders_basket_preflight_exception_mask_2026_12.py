"""
2026-12 real-money audit follow-up — sibling leak of the basket-order
preflight-exception path, flagged (but explicitly left out of scope) by
the agent that shipped `4f3160f0a` / `7466d1f60` / `70a8959de` /
`af1bbbf13` earlier this session.

`basket_order_handler`'s per-leg preflight call
(`backend.api.algo.actions.run_preflight`) is wrapped in a bare
`except Exception as _bk_pf_err`. `run_preflight` → `_preflight_
build_basket_orders` → `broker.normalise_qty()` → `RemoteBroker.
translate_qty()` → `self._call("translate_qty", ...)` can raise an
exception shaped exactly like `RemoteBroker._call()`'s own raw-account
text (`f"{self._account}.{method} failed: ..."`) — the same conn_service
RPC-failure shape already fixed for `/ticket`'s `_ticket_run_preflight`
in commit `af1bbbf13`. Before this fix, that raw text reached
`BasketLegResult.error`, which is returned straight to the HTTP client
in `/api/orders/basket`'s response body, unmasked.

Fix: `str(_bk_pf_err)` is masked via `mask_account_in_text()` BEFORE
truncation to `[:240]` (mask-before-slice, same convention as every
other fix in this chain) — identical pattern to `af1bbbf13`'s fix for
`_ticket_run_preflight` in `orders_place.py`.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.schemas import BasketGroup, BasketLeg, BasketOrderRequest
from backend.shared.helpers import utils as utils_mod
from backend.shared.helpers.utils import mask_account, register_accounts

_RAW_ACCOUNT = "ZG0790"


@pytest.fixture(autouse=True)
def _isolate_account_registry():
    """`register_accounts()` mutates a process-global registry — save and
    restore it so this file's deterministic mask doesn't leak into other
    test modules."""
    saved = dict(utils_mod._REGISTRY)
    register_accounts([_RAW_ACCOUNT])
    yield
    utils_mod._REGISTRY = saved


@pytest.fixture
def mock_request():
    """Minimal Litestar request with is_demo=False (mirrors
    test_orders_basket_close_intent.py's fixture)."""
    req = MagicMock()
    req.state = SimpleNamespace(is_demo=False)
    return req


class TestBasketPreflightExceptionAccountMasking:
    """Sibling leak of `af1bbbf13` (`_ticket_run_preflight`'s HTTP 503),
    for the basket-order per-leg preflight path."""

    @pytest.mark.asyncio
    async def test_remote_broker_shaped_exception_never_leaks_raw_account(
        self, mock_request,
    ):
        from backend.api.routes.orders_basket import basket_order_handler

        leg = BasketLeg(
            tradingsymbol="SBIN",
            exchange="NSE",
            transaction_type="BUY",
            quantity=10,
            order_type="LIMIT",
            price=500.0,
        )
        request_data = BasketOrderRequest(groups=[
            BasketGroup(account=_RAW_ACCOUNT, legs=[leg])
        ])

        raw_exc = RuntimeError(
            f"{_RAW_ACCOUNT}.translate_qty failed: conn_service rejected"
        )

        with patch(
            "backend.brokers.registry._loaded_accounts",
            return_value=[_RAW_ACCOUNT],
        ), patch(
            "backend.api.routes.orders_basket._resolve_target_pct",
            return_value=0.0,
        ), patch(
            "backend.api.algo.actions.run_preflight",
            new=AsyncMock(side_effect=raw_exc),
        ), patch(
            "backend.api.algo.agent_engine._symbol_exchange_open",
            return_value=True,
        ), patch(
            "backend.api.algo.agent_engine._build_now_ctx",
            return_value=MagicMock(),
        ), patch(
            "backend.shared.helpers.utils.is_prod_branch", return_value=True,
        ), patch(
            "backend.shared.helpers.settings.get_bool", return_value=False,
        ):
            result = await basket_order_handler(request_data, mock_request)

        assert len(result.groups) == 1
        leg_result = result.groups[0].results[0]
        assert leg_result.status == "error"
        error = leg_result.error or ""
        assert _RAW_ACCOUNT not in error, (
            f"raw broker account code leaked into the basket preflight "
            f"error response: {error!r}"
        )
        assert mask_account(_RAW_ACCOUNT) in error

    @pytest.mark.asyncio
    async def test_message_without_account_code_passes_through_unchanged(
        self, mock_request,
    ):
        """A message carrying no account-shaped token is not mangled by
        the mask pass, and still reaches the response."""
        from backend.api.routes.orders_basket import basket_order_handler

        leg = BasketLeg(
            tradingsymbol="SBIN",
            exchange="NSE",
            transaction_type="BUY",
            quantity=10,
            order_type="LIMIT",
            price=500.0,
        )
        request_data = BasketOrderRequest(groups=[
            BasketGroup(account=_RAW_ACCOUNT, legs=[leg])
        ])

        raw_exc = RuntimeError("broker temporarily unreachable")

        with patch(
            "backend.brokers.registry._loaded_accounts",
            return_value=[_RAW_ACCOUNT],
        ), patch(
            "backend.api.routes.orders_basket._resolve_target_pct",
            return_value=0.0,
        ), patch(
            "backend.api.algo.actions.run_preflight",
            new=AsyncMock(side_effect=raw_exc),
        ), patch(
            "backend.api.algo.agent_engine._symbol_exchange_open",
            return_value=True,
        ), patch(
            "backend.api.algo.agent_engine._build_now_ctx",
            return_value=MagicMock(),
        ), patch(
            "backend.shared.helpers.utils.is_prod_branch", return_value=True,
        ), patch(
            "backend.shared.helpers.settings.get_bool", return_value=False,
        ):
            result = await basket_order_handler(request_data, mock_request)

        leg_result = result.groups[0].results[0]
        assert leg_result.status == "error"
        assert "broker temporarily unreachable" in (leg_result.error or "")
