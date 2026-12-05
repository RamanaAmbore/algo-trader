"""
Sprint 2 — dev cannot modify/cancel/kill a live broker order.

Dev and prod share the SAME real broker connection via conn_service
(CLAUDE.md's broker-isolation note). Before this fix, `modify_order`,
`cancel_order`, `cancel_all_orders` (and `kill_chase`'s live branch) had
zero dev/prod check — an admin on dev.ramboq.com holding a real broker
order id could mutate a genuinely live prod order.

Covers:
  - `modify_order` / `cancel_order` / `cancel_all_orders` each 403 on dev.
  - The same three routes reach their real handler logic on prod (the
    guard must not accidentally also block prod).
  - `kill_chase` on a `mode='live'` row is blocked on dev; on a
    `mode='paper'` row it still works on dev (the critical
    regression-proof — this must never become a blanket dev-wide
    chase-kill block).
  - The MCP mirrors (`_res_cancel_live` / `_mcp_modify_live`) surface the
    identical 403 on dev, since they call the controller handlers'
    `.fn` directly.
"""

import pytest
from contextlib import asynccontextmanager
from unittest.mock import MagicMock, AsyncMock, patch

from litestar import Request
from litestar.exceptions import HTTPException


def _mock_request(is_demo: bool = False):
    req = MagicMock(spec=Request)
    req.state = MagicMock()
    req.state.is_demo = is_demo
    return req


def _make_session_ctx(mock_row):
    """Return an async context-manager factory yielding a session that
    yields mock_row — mirrors test_kill_chase_paper.py's helper."""
    mock_s = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none = MagicMock(return_value=mock_row)
    mock_s.execute = AsyncMock(return_value=mock_result)
    mock_s.commit = AsyncMock()

    @asynccontextmanager
    async def _ctx():
        yield mock_s

    return _ctx, mock_s


# ── modify_order ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_modify_order_403_on_dev():
    from backend.api.routes.orders import OrdersController

    req = _mock_request()
    with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
         patch("backend.api.routes.orders.is_prod_branch", return_value=False), \
         patch("backend.api.routes.orders._broker_for") as mock_broker_for:
        from backend.api.schemas import ModifyOrderRequest

        ctrl = OrdersController.__new__(OrdersController)
        with pytest.raises(HTTPException) as exc_info:
            await OrdersController.modify_order.fn(
                ctrl,
                order_id="abc123",
                data=ModifyOrderRequest(account="ZG0790", price=101.5),
                request=req,
            )
    assert exc_info.value.status_code == 403
    assert "dev" in str(exc_info.value.detail).lower()
    mock_broker_for.assert_not_called()


@pytest.mark.asyncio
async def test_modify_order_reaches_handler_on_prod():
    from backend.api.routes.orders import OrdersController
    from backend.api.schemas import ModifyOrderRequest

    req = _mock_request()
    mock_broker = MagicMock()
    mock_broker.modify_order = MagicMock(return_value=None)

    with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
         patch("backend.api.routes.orders.is_prod_branch", return_value=True), \
         patch("backend.api.routes.orders._broker_for", return_value=mock_broker), \
         patch("backend.api.routes.orders.invalidate"):
        ctrl = OrdersController.__new__(OrdersController)
        result = await OrdersController.modify_order.fn(
            ctrl,
            order_id="abc123",
            data=ModifyOrderRequest(account="ZG0790", price=101.5),
            request=req,
        )

    assert result.order_id == "abc123"
    mock_broker.modify_order.assert_called_once()


# ── cancel_order ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_cancel_order_403_on_dev():
    from backend.api.routes.orders import OrdersController

    req = _mock_request()
    with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
         patch("backend.api.routes.orders.is_prod_branch", return_value=False), \
         patch("backend.api.routes.orders._broker_for") as mock_broker_for:
        ctrl = OrdersController.__new__(OrdersController)
        with pytest.raises(HTTPException) as exc_info:
            await OrdersController.cancel_order.fn(
                ctrl, order_id="abc123", request=req,
                account="ZG0790", variety="regular",
            )
    assert exc_info.value.status_code == 403
    assert "dev" in str(exc_info.value.detail).lower()
    mock_broker_for.assert_not_called()


@pytest.mark.asyncio
async def test_cancel_order_reaches_handler_on_prod():
    from backend.api.routes.orders import OrdersController

    req = _mock_request()
    mock_broker = MagicMock()
    mock_broker.cancel_order = MagicMock(return_value=None)

    with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
         patch("backend.api.routes.orders.is_prod_branch", return_value=True), \
         patch("backend.api.routes.orders._broker_for", return_value=mock_broker), \
         patch("backend.api.routes.orders.invalidate"):
        ctrl = OrdersController.__new__(OrdersController)
        result = await OrdersController.cancel_order.fn(
            ctrl, order_id="abc123", request=req,
            account="ZG0790", variety="regular",
        )

    assert result.order_id == "abc123"
    mock_broker.cancel_order.assert_called_once()


# ── cancel_all_orders ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_cancel_all_orders_403_on_dev():
    from backend.api.routes.orders import OrdersController
    from backend.api.schemas import CancelAllOrdersRequest

    req = _mock_request()
    with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
         patch("backend.api.routes.orders.is_prod_branch", return_value=False), \
         patch("backend.api.algo.actions_live.cancel_all_orders_scoped",
               new=AsyncMock(return_value=(0, 0))) as mock_scoped:
        ctrl = OrdersController.__new__(OrdersController)
        with pytest.raises(HTTPException) as exc_info:
            await OrdersController.cancel_all_orders.fn(
                ctrl, data=CancelAllOrdersRequest(scope="total"), request=req,
            )
    assert exc_info.value.status_code == 403
    assert "dev" in str(exc_info.value.detail).lower()
    mock_scoped.assert_not_called()


@pytest.mark.asyncio
async def test_cancel_all_orders_reaches_handler_on_prod():
    from backend.api.routes.orders import OrdersController
    from backend.api.schemas import CancelAllOrdersRequest

    req = _mock_request()
    with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
         patch("backend.api.routes.orders.is_prod_branch", return_value=True), \
         patch("backend.api.algo.actions_live.cancel_all_orders_scoped",
               new=AsyncMock(return_value=(3, 0))), \
         patch("backend.api.routes.orders.invalidate"):
        ctrl = OrdersController.__new__(OrdersController)
        result = await OrdersController.cancel_all_orders.fn(
            ctrl, data=CancelAllOrdersRequest(scope="total"), request=req,
        )

    assert result.cancelled == 3
    assert result.errors == 0


# ── kill_chase ────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_kill_chase_live_blocked_on_dev():
    """kill_chase on a mode='live' row must 403 on dev, before any
    broker call / mark_order_killed / mark_killed side effect."""
    from backend.api.routes.orders import OrdersController

    mock_row = MagicMock()
    mock_row.id = 55
    mock_row.mode = "live"
    mock_row.status = "OPEN"
    mock_row.broker_order_id = "BRK-1"
    mock_row.detail = ""

    session_ctx, _ = _make_session_ctx(mock_row)
    req = _mock_request()

    with patch("backend.api.database.async_session", session_ctx), \
         patch("backend.api.routes.orders.is_prod_branch", return_value=False), \
         patch("backend.api.algo.chase.mark_order_killed") as mock_mok, \
         patch("backend.api.algo.chase.mark_killed") as mock_mk:
        ctrl = OrdersController.__new__(OrdersController)
        with pytest.raises(HTTPException) as exc_info:
            await OrdersController.kill_chase.fn(ctrl, 55, req)

    assert exc_info.value.status_code == 403
    assert "dev" in str(exc_info.value.detail).lower()
    mock_mok.assert_not_called()
    mock_mk.assert_not_called()


@pytest.mark.asyncio
async def test_kill_chase_paper_still_works_on_dev():
    """kill_chase on a mode='paper' row must keep working on dev — the
    critical regression-proof: the fix must never become a blanket
    dev-wide chase-kill block."""
    from backend.api.routes.orders import OrdersController

    mock_row = MagicMock()
    mock_row.id = 56
    mock_row.mode = "paper"
    mock_row.status = "OPEN"
    mock_row.detail = "some detail"

    session_ctx, _ = _make_session_ctx(mock_row)
    req = _mock_request()

    mock_eng = MagicMock()
    mock_eng.cancel_paper_order = MagicMock(return_value=True)

    with patch("backend.api.database.async_session", session_ctx), \
         patch("backend.api.routes.orders.is_prod_branch", return_value=False), \
         patch("backend.api.algo.paper.get_prod_paper_engine", return_value=mock_eng), \
         patch("backend.api.routes.orders.invalidate"), \
         patch("backend.api.algo.order_events.write_event", AsyncMock()):
        ctrl = OrdersController.__new__(OrdersController)
        result = await OrdersController.kill_chase.fn(ctrl, 56, req)

    assert result["ok"] is True
    assert result.get("err") is None
    mock_eng.cancel_paper_order.assert_called_once_with(mock_row.id)


@pytest.mark.asyncio
async def test_kill_chase_live_unblocked_on_prod():
    """Sanity: the same mode='live' row on prod is NOT blocked by this
    guard (it proceeds to the live broker-cancel dispatch path)."""
    from backend.api.routes.orders import OrdersController

    mock_row = MagicMock()
    mock_row.id = 57
    mock_row.mode = "live"
    mock_row.status = "OPEN"
    mock_row.broker_order_id = "BRK-57"
    mock_row.detail = ""
    mock_row.account = "ZG0790"

    session_ctx, _ = _make_session_ctx(mock_row)
    req = _mock_request()

    with patch("backend.api.database.async_session", session_ctx), \
         patch("backend.api.routes.orders.is_prod_branch", return_value=True), \
         patch("backend.api.algo.chase.mark_order_killed"), \
         patch("backend.api.algo.chase.mark_killed"), \
         patch("backend.api.algo.chase.is_chase_active", return_value=False), \
         patch("backend.api.routes.orders._rco_kill_resolve_cancel_failed",
               new=AsyncMock(return_value=None)), \
         patch("backend.api.routes.orders._rco_dispatch_kill",
               new=AsyncMock(return_value="")), \
         patch("backend.api.routes.orders.invalidate"), \
         patch("backend.api.algo.order_events.write_event", AsyncMock()):
        ctrl = OrdersController.__new__(OrdersController)
        result = await OrdersController.kill_chase.fn(ctrl, 57, req)

    # Did not 403 on the branch guard — reached the real dispatch path.
    assert result["ok"] is True
    assert result["status"] == "CANCELLED"


# ── MCP mirrors (lab.py) ─────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_mcp_res_cancel_live_403_on_dev():
    """`_res_cancel_live` calls OrdersController.cancel_order.fn directly
    — confirms the MCP path reaches the SAME guarded handler and
    surfaces the identical 403 on dev."""
    from backend.api.routes.lab import _res_cancel_live

    req = _mock_request()
    data = MagicMock()
    data.variety = "regular"
    audit_calls = []

    async def _audit(status_, summary):
        audit_calls.append((status_, summary))

    with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
         patch("backend.api.routes.orders.is_prod_branch", return_value=False), \
         patch("backend.api.routes.orders._broker_for") as mock_broker_for:
        with pytest.raises(HTTPException) as exc_info:
            await _res_cancel_live(
                "abc123", "ZG0790", data, "req-1", 1, _audit, req,
            )

    assert exc_info.value.status_code == 403
    assert "dev" in str(exc_info.value.detail).lower()
    mock_broker_for.assert_not_called()
    assert audit_calls and audit_calls[0][0] == "error"


@pytest.mark.asyncio
async def test_mcp_res_cancel_live_reaches_handler_on_prod():
    """The MCP mirror's prod path is not accidentally blocked either —
    it must reach the real broker call on prod, same as the direct
    route."""
    from backend.api.routes.lab import _res_cancel_live

    req = _mock_request()
    data = MagicMock()
    data.variety = "regular"
    mock_broker = MagicMock()
    mock_broker.cancel_order = MagicMock(return_value=None)
    audit_calls = []

    async def _audit(status_, summary):
        audit_calls.append((status_, summary))

    with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
         patch("backend.api.routes.orders.is_prod_branch", return_value=True), \
         patch("backend.api.routes.orders._broker_for", return_value=mock_broker), \
         patch("backend.api.routes.orders.invalidate"):
        res = await _res_cancel_live(
            "abc123", "ZG0790", data, "req-1", 1, _audit, req,
        )

    assert res.order_id == "abc123"
    mock_broker.cancel_order.assert_called_once()
    assert audit_calls and audit_calls[0][0] == "ok"


@pytest.mark.asyncio
async def test_mcp_modify_live_403_on_dev():
    """`_mcp_modify_live` calls OrdersController.modify_order.fn directly
    — confirms the MCP path reaches the SAME guarded handler and
    surfaces the identical 403 on dev."""
    from backend.api.routes.lab import _mcp_modify_live

    req = _mock_request()
    data = MagicMock()
    data.price = 101.5
    data.order_type = None
    data.trigger_price = None
    data.validity = None
    data.variety = "regular"
    audit_calls = []

    async def _audit(status_, summary):
        audit_calls.append((status_, summary))

    with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
         patch("backend.api.routes.orders.is_prod_branch", return_value=False), \
         patch("backend.api.routes.orders._broker_for") as mock_broker_for:
        with pytest.raises(HTTPException) as exc_info:
            await _mcp_modify_live(
                "abc123", 0, data, "ZG0790", "price", "req-1", 1, _audit, req,
            )

    assert exc_info.value.status_code == 403
    assert "dev" in str(exc_info.value.detail).lower()
    mock_broker_for.assert_not_called()
    assert audit_calls and audit_calls[0][0] == "error"


@pytest.mark.asyncio
async def test_mcp_modify_live_reaches_handler_on_prod():
    """The MCP modify mirror's prod path is not accidentally blocked
    either — it must reach the real broker call on prod."""
    from backend.api.routes.lab import _mcp_modify_live

    req = _mock_request()
    data = MagicMock()
    data.price = 101.5
    data.order_type = None
    data.trigger_price = None
    data.validity = None
    data.variety = "regular"
    mock_broker = MagicMock()
    mock_broker.modify_order = MagicMock(return_value=None)
    audit_calls = []

    async def _audit(status_, summary):
        audit_calls.append((status_, summary))

    with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
         patch("backend.api.routes.orders.is_prod_branch", return_value=True), \
         patch("backend.api.routes.orders._broker_for", return_value=mock_broker), \
         patch("backend.api.routes.orders.invalidate"):
        res = await _mcp_modify_live(
            "abc123", 0, data, "ZG0790", "price", "req-1", 1, _audit, req,
        )

    assert res.order_id == "abc123"
    mock_broker.modify_order.assert_called_once()
    assert audit_calls and audit_calls[0][0] == "ok"


# ── Direct unit tests for the two new helper functions ─────────────────────
# Isolated from the controller/route plumbing above — these pin each
# helper's own branch logic independently, per the operator's explicit
# instruction that aggregate coverage is a floor, not a substitute for
# per-function branch coverage.

class TestRefuseBrokerMutationOnDev:
    """`_refuse_broker_mutation_on_dev(what)` — the shared, unconditional
    guard used directly by modify_order/cancel_order/cancel_all_orders."""

    def test_no_op_on_prod(self):
        from backend.api.routes.orders import _refuse_broker_mutation_on_dev

        with patch("backend.api.routes.orders.is_prod_branch", return_value=True):
            # Must not raise.
            _refuse_broker_mutation_on_dev("modification")

    def test_raises_403_on_dev_with_what_interpolated(self):
        from backend.api.routes.orders import _refuse_broker_mutation_on_dev

        with patch("backend.api.routes.orders.is_prod_branch", return_value=False):
            with pytest.raises(HTTPException) as exc_info:
                _refuse_broker_mutation_on_dev("kill")

        assert exc_info.value.status_code == 403
        detail = str(exc_info.value.detail)
        assert "kill" in detail
        assert "disabled on dev" in detail.lower()
        assert "dev shares prod" in detail.lower()

    def test_different_what_value_is_reflected_verbatim(self):
        """Each caller passes its own action word ('modification',
        'cancellation', 'kill') — confirms the helper doesn't hardcode
        one of them."""
        from backend.api.routes.orders import _refuse_broker_mutation_on_dev

        with patch("backend.api.routes.orders.is_prod_branch", return_value=False):
            with pytest.raises(HTTPException) as exc_info:
                _refuse_broker_mutation_on_dev("cancellation")

        assert "cancellation" in str(exc_info.value.detail)


class TestRcoKillRefuseLiveOnDev:
    """`_rco_kill_refuse_live_on_dev(row)` — kill_chase's narrower,
    mode-scoped guard. Every branch of `(row.mode or "").lower() ==
    "live"` combined with `is_prod_branch()`, tested in isolation from
    the surrounding controller method."""

    def _row(self, mode):
        row = MagicMock()
        row.mode = mode
        return row

    def test_live_mode_on_dev_raises(self):
        from backend.api.routes.orders import _rco_kill_refuse_live_on_dev

        with patch("backend.api.routes.orders.is_prod_branch", return_value=False):
            with pytest.raises(HTTPException) as exc_info:
                _rco_kill_refuse_live_on_dev(self._row("live"))
        assert exc_info.value.status_code == 403

    def test_live_mode_on_prod_does_not_raise(self):
        from backend.api.routes.orders import _rco_kill_refuse_live_on_dev

        with patch("backend.api.routes.orders.is_prod_branch", return_value=True):
            _rco_kill_refuse_live_on_dev(self._row("live"))  # must not raise

    def test_live_mode_is_case_insensitive(self):
        """Confirms the `.lower()` normalisation — an uppercase or
        mixed-case 'live' value must still be caught on dev."""
        from backend.api.routes.orders import _rco_kill_refuse_live_on_dev

        with patch("backend.api.routes.orders.is_prod_branch", return_value=False):
            for raw in ("LIVE", "Live", "lIvE"):
                with pytest.raises(HTTPException):
                    _rco_kill_refuse_live_on_dev(self._row(raw))

    @pytest.mark.parametrize("mode", ["paper", "shadow", "sim", "replay"])
    def test_non_live_modes_on_dev_do_not_raise(self, mode):
        """Every non-live chase mode stays unaffected on dev — the
        critical regression-proof that this never becomes a blanket
        dev-wide kill block, extended beyond just 'paper'."""
        from backend.api.routes.orders import _rco_kill_refuse_live_on_dev

        with patch("backend.api.routes.orders.is_prod_branch", return_value=False):
            _rco_kill_refuse_live_on_dev(self._row(mode))  # must not raise

    @pytest.mark.parametrize("malformed", [None, "", "   "])
    def test_malformed_or_missing_mode_on_dev_does_not_raise(self, malformed):
        """A row with no mode at all (None/empty/whitespace-only) must
        never be mistaken for 'live' — `(row.mode or "").lower()` is the
        fail-safe here; a malformed value must fail OPEN (not block a
        legitimate non-live kill), never fail closed by accident."""
        from backend.api.routes.orders import _rco_kill_refuse_live_on_dev

        with patch("backend.api.routes.orders.is_prod_branch", return_value=False):
            _rco_kill_refuse_live_on_dev(self._row(malformed))  # must not raise

    def test_delegates_to_the_shared_helper_not_a_duplicate_check(self):
        """Confirms this is a thin wrapper around
        `_refuse_broker_mutation_on_dev`, not a second independent
        is_prod_branch()/HTTPException implementation that could drift
        out of sync with it."""
        from backend.api.routes import orders as orders_mod

        with patch.object(orders_mod, "_refuse_broker_mutation_on_dev") as mock_refuse:
            orders_mod._rco_kill_refuse_live_on_dev(self._row("live"))
        mock_refuse.assert_called_once_with("kill")

    def test_non_live_mode_never_calls_the_shared_helper(self):
        from backend.api.routes import orders as orders_mod

        with patch.object(orders_mod, "_refuse_broker_mutation_on_dev") as mock_refuse:
            orders_mod._rco_kill_refuse_live_on_dev(self._row("paper"))
        mock_refuse.assert_not_called()


@pytest.mark.asyncio
async def test_kill_chase_malformed_mode_row_not_blocked_on_dev():
    """Integration-level companion to
    `TestRcoKillRefuseLiveOnDev::test_malformed_or_missing_mode_on_dev_does_not_raise`
    — a real `AlgoOrder` row with `mode=None` (e.g. a legacy/corrupt
    row) must still be killable on dev, through the full kill_chase
    path, not just the isolated helper."""
    from backend.api.routes.orders import OrdersController

    mock_row = MagicMock()
    mock_row.id = 58
    mock_row.mode = None
    mock_row.status = "OPEN"
    mock_row.broker_order_id = "BRK-58"
    mock_row.detail = ""
    mock_row.account = "ZG0790"

    session_ctx, _ = _make_session_ctx(mock_row)
    req = _mock_request()

    with patch("backend.api.database.async_session", session_ctx), \
         patch("backend.api.routes.orders.is_prod_branch", return_value=False), \
         patch("backend.api.algo.chase.mark_order_killed"), \
         patch("backend.api.algo.chase.mark_killed"), \
         patch("backend.api.algo.chase.is_chase_active", return_value=False), \
         patch("backend.api.routes.orders._rco_kill_resolve_cancel_failed",
               new=AsyncMock(return_value=None)), \
         patch("backend.api.routes.orders._rco_dispatch_kill",
               new=AsyncMock(return_value="")), \
         patch("backend.api.routes.orders.invalidate"), \
         patch("backend.api.algo.order_events.write_event", AsyncMock()):
        ctrl = OrdersController.__new__(OrdersController)
        result = await OrdersController.kill_chase.fn(ctrl, 58, req)

    # Did not 403 — a None mode is never mistaken for 'live'.
    assert result["ok"] is True
