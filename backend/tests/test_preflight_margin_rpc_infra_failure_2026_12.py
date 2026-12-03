"""
2026-12 real-money audit fix — a transient RPC/transport-layer failure
on the basket-margin broker call (conn_service timeout, 5xx, auth/
rate-limit — NOT a real broker answer about margin) must never be
misclassified as a confirmed MARGIN_SHORTFALL, purely because
`RemoteBroker`'s own error-wrapper message embeds the method name
`basket_order_margins`, which contains the word "margin" regardless of
cause.

Root cause: `backend/brokers/client/remote_broker.py`'s `_call()`
builds every RPC error string in the shape
"{account}.basket_order_margins failed: ..." (or "conn_service
unreachable for {account}.basket_order_margins: ...") for ANY failure
of that call. The two keyword classifiers in
`backend/api/algo/actions_preflight.py` (`_preflight_check_margin`'s
raised-exception branch, and `diagnose_live_failure`'s basket_margin-
raised branch) read that string and confirmed a shortfall purely
because of this method-name coincidence — blocking a real, placeable
close/order on a pure infra blip, in prod cutover mode
(`RAMBOQ_USE_CONN_SERVICE=1`), which affects Kite, the primary broker
(Kite has no close exemption, unlike Dhan/Groww).

Fix (this file's coverage):
  1. `RemoteBroker._call()` tags a genuine transport failure with
     `_rpc_transport_failure = True` on the raised `BrokerNetworkError`
     (see `test_remote_broker.py` for the unit-level proof), and
     preserves the broker's own un-prefixed error text separately
     (`_rpc_broker_message`) on its `{ok: false}` branch.
  2. `_pf_margin_exception_is_rpc_infra_failure()` (actions_preflight.py)
     recognises that tag plus `BrokerNetworkError`/`BrokerAuthError`/
     `BrokerRateLimitError` as "never a real margin answer" and routes
     to the EXISTING inconclusive-diagnostics mechanism (same shape the
     leg-error branch already uses) — never a confirmed shortfall.
  3. `diagnose_live_failure()` reports this case accurately (no longer
     "margin shortfall"), restores the original failing order's own
     error text (`orig`) on every branch, and masks the account code.
  4. The account code is masked wherever this text reaches a
     diagnostics dict or a caller-facing message.

These tests drive the REAL `RemoteBroker._call()` production code
(only the httpx client is mocked) to produce the REAL exception
object with the REAL `_rpc_transport_failure`/`_rpc_broker_message`
attributes `remote_broker.py` sets — never a hand-built string the
test merely believes the production code would produce. This is the
only way to prove the fix closes the real, deployed failure mode
(RemoteBroker is wired into `backend.brokers.registry.get_broker()`
only when `RAMBOQ_USE_CONN_SERVICE=1` — prod cutover mode).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from backend.brokers.client.remote_broker import RemoteBroker
from backend.brokers.errors import BrokerInputError, BrokerNetworkError
from backend.api.algo.actions_preflight import (
    _preflight_check_margin,
    diagnose_live_failure,
)


def _real_remote_broker_raising_connect_timeout(account: str) -> RemoteBroker:
    """A real `RemoteBroker` whose underlying httpx client raises a
    genuine connection-timeout — drives the REAL `_call()` code path."""
    broker = RemoteBroker(account)
    mock_client = MagicMock()
    mock_client.post.side_effect = httpx.ConnectTimeout("UDS/conn_service timed out")
    return broker, mock_client


def _real_remote_broker_with_ok_false(
    account: str, *, error: str, error_type: str,
) -> "tuple[RemoteBroker, MagicMock]":
    """A real `RemoteBroker` whose conn_service call returns a genuine
    `{ok: false}` payload — drives the REAL `_call()` mapping code."""
    broker = RemoteBroker(account)
    mock_client = MagicMock()
    mock_client.post.return_value = MagicMock(
        status_code=200,
        is_success=True,
        json=lambda: {"ok": False, "error": error, "error_type": error_type},
    )
    return broker, mock_client


_MARGINS_RES_OK = ({"enabled": True, "net": 500000.0}, None)
_MARGIN_CTX = {
    "is_dhan_groww": False, "enforce": True, "side": "", "product": None,
    "broker_id": "zerodha_kite",
}


class TestRpcTransportFailureIsInconclusiveNotAConfirmedShortfall:
    """(a) a simulated RemoteBroker RPC timeout/connection-error on the
    margin call classifies as INCONCLUSIVE, never a confirmed
    shortfall, and does NOT block an otherwise-valid close."""

    @pytest.mark.asyncio
    async def test_connect_timeout_classifies_as_inconclusive_not_blocked(self):
        broker, mock_client = _real_remote_broker_raising_connect_timeout("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client",
                    return_value=mock_client):
            with pytest.raises(BrokerNetworkError) as exc_info:
                broker.basket_order_margins([{"exchange": "MCX"}])
        real_exc = exc_info.value
        assert real_exc._rpc_transport_failure is True

        blockers, diag = await _preflight_check_margin(
            real_exc, _MARGINS_RES_OK, "commodity", "ZG0790",
            "GOLD26OCT146000PE", 100, loop=None, exchange="MCX",
            lot_size=100, margin_ctx=_MARGIN_CTX,
        )

        codes = [b["code"] for b in blockers]
        assert "MARGIN_SHORTFALL" not in codes, (
            f"an RPC/transport failure must never be read as a confirmed "
            f"shortfall merely because the method is named "
            f"basket_order_margins, got {blockers}"
        )
        assert diag.get("basket_margin_used") is None
        assert diag.get("margin_check_inconclusive")
        assert not diag.get("margin_would_block")

    @pytest.mark.asyncio
    async def test_connect_timeout_never_blocks_a_server_verified_close_e2e(self):
        """End-to-end through `run_preflight()` for a server-verified
        close — the real-money scenario this fix protects. Kite has no
        close exemption (its own `basket_order_margins` nets closes
        itself), so a false MARGIN_SHORTFALL here would have blocked a
        real close on a pure infra blip."""
        from backend.api.algo.actions import run_preflight

        real_remote, mock_client = _real_remote_broker_raising_connect_timeout("ZG0790")

        stub = MagicMock()
        stub.broker_id = "zerodha_kite"
        stub.profile.return_value = {"exchanges": ["NSE", "NFO", "BSE", "MCX", "CDS"]}
        stub.instruments.return_value = [{
            "tradingsymbol": "GOLD26OCT146000PE",
            "exchange":      "MCX",
            "instrument_type": "PE",
            "freeze_qty":    6000,
            "lot_size":      100,
            "tick_size":     1.0,
        }]
        stub.margins.return_value = {
            "commodity": {"enabled": True, "net": 500000.0},
            "equity":    {"enabled": True, "net": 500000.0},
        }
        stub.normalise_qty.side_effect = lambda exchange, qty, lot_size: int(qty)
        # The one real production code path under test: the REAL
        # RemoteBroker.basket_order_margins bound method.
        stub.basket_order_margins = real_remote.basket_order_margins

        conns = MagicMock()
        conns.conn = {"ZG0790": object()}

        with patch("backend.brokers.client.remote_broker._get_client",
                    return_value=mock_client), \
             patch("backend.brokers.connections.Connections", return_value=conns), \
             patch("backend.brokers.registry.get_broker", return_value=stub), \
             patch("backend.brokers.adapters.kite.get_lot_size",
                   new=AsyncMock(return_value=100)), \
             patch("backend.shared.helpers.settings.get_bool", return_value=True):
            result = await run_preflight("ZG0790", {
                "exchange":      "MCX",
                "tradingsymbol": "GOLD26OCT146000PE",
                "quantity":      100,
                "order_type":    "LIMIT",
                "product":       "NRML",
                "variety":       "regular",
                "side":          "SELL",
                "price":         5100.0,
                "intent":        "close",
            })

        assert result["ok"] is True, (
            f"an RPC/transport failure on the margin re-check must never "
            f"block an otherwise-valid, server-verified close, got {result}"
        )
        codes = [b["code"] for b in result["blocked"]]
        assert "MARGIN_SHORTFALL" not in codes
        assert result["diagnostics"].get("margin_check_inconclusive")


class TestGenuineMarginShortfallStillConfirmed:
    """(b) regression guard — the REAL detection path must be
    unaffected: a genuine broker-reported margin shortfall must still
    correctly classify as a confirmed MARGIN_SHORTFALL. This is the
    "didn't break real detection" case — proven both for the pre-
    existing direct (non-cutover) SDK path AND for the cutover-mode
    RemoteBroker path this fix touches."""

    @pytest.mark.asyncio
    async def test_plain_untyped_exception_with_margin_text_still_blocks(self):
        """Direct (non-cutover) SDK path — unchanged by this fix: a
        plain, untyped `Exception` whose text genuinely describes a
        margin problem must still produce a MARGIN_SHORTFALL blocker."""
        bm_exception = Exception(
            "Insufficient funds. Margin required: 650000.00. "
            "Margin available: 500000.00."
        )

        blockers, diag = await _preflight_check_margin(
            bm_exception, _MARGINS_RES_OK, "commodity", "ZG0790",
            "GOLD26OCT146000PE", 100, loop=None, exchange="MCX",
            lot_size=100, margin_ctx=_MARGIN_CTX,
        )

        codes = [b["code"] for b in blockers]
        assert "MARGIN_SHORTFALL" in codes, (
            f"a genuine margin-shortfall-shaped error must still "
            f"confirm a real shortfall, got {blockers}"
        )
        assert not diag.get("margin_check_inconclusive")

    @pytest.mark.asyncio
    async def test_remote_broker_genuine_margin_shortfall_still_blocks(self):
        """Cutover-mode (RemoteBroker) path — the real scenario this
        fix is scoped to: a REAL `RemoteBroker`-raised exception whose
        broker-reported content genuinely describes a margin shortfall
        (mapped to `BrokerInputError`, exactly as Kite's real
        `InputException` would be via `_kite_exc`) must STILL produce a
        confirmed MARGIN_SHORTFALL — proving this fix narrows the gap
        to transport/auth/rate-limit failures only, and does not
        swallow a real detection."""
        broker, mock_client = _real_remote_broker_with_ok_false(
            "ZG0790",
            error="Insufficient funds. Margin required: 650000.00. "
                  "Margin available: 500000.00.",
            error_type="BrokerInputError",
        )

        with patch("backend.brokers.client.remote_broker._get_client",
                    return_value=mock_client):
            with pytest.raises(BrokerInputError) as exc_info:
                broker.basket_order_margins([{"exchange": "MCX"}])
        real_exc = exc_info.value
        assert not getattr(real_exc, "_rpc_transport_failure", False)

        blockers, diag = await _preflight_check_margin(
            real_exc, _MARGINS_RES_OK, "commodity", "ZG0790",
            "GOLD26OCT146000PE", 100, loop=None, exchange="MCX",
            lot_size=100, margin_ctx=_MARGIN_CTX,
        )

        codes = [b["code"] for b in blockers]
        assert "MARGIN_SHORTFALL" in codes, (
            f"a genuine, broker-confirmed margin shortfall surfaced "
            f"through RemoteBroker must still block, got {blockers}"
        )
        assert not diag.get("margin_check_inconclusive")


class TestDiagnoseLiveFailureRpcInfraFailureMessage:
    """(c) `diagnose_live_failure`'s message for the RPC-failure case
    no longer says "margin shortfall" and preserves the original
    failing order's own error text."""

    @pytest.fixture(autouse=True)
    def _patch_lot_size(self, monkeypatch):
        async def _fake_lot_size(_exch, _sym):
            return 1
        monkeypatch.setattr(
            "backend.brokers.adapters.kite.get_lot_size", _fake_lot_size,
        )

    @pytest.mark.asyncio
    async def test_connect_timeout_message_does_not_say_margin_shortfall(self):
        broker, mock_client = _real_remote_broker_raising_connect_timeout("ZG0790")
        stub = MagicMock()
        stub.broker_id = "zerodha_kite"
        stub.normalise_qty.side_effect = lambda _exch, qty, _ls: qty
        stub.basket_order_margins = broker.basket_order_margins

        order = {
            "exchange": "MCX", "symbol": "GOLD26OCT146000PE", "side": "BUY",
            "qty": 100, "order_type": "LIMIT", "product": "NRML", "price": 5116.0,
        }
        original_kite_error = (
            "Insufficient funds. Margin required: 10469428.00. "
            "Margin available: 10333759.74."
        )

        with patch("backend.brokers.client.remote_broker._get_client",
                    return_value=mock_client):
            diag = await diagnose_live_failure(stub, order, original_kite_error)

        low = diag.lower()
        assert "margin shortfall" not in low, (
            f"an RPC/transport failure on the re-check must never be "
            f"reported as a margin shortfall, got: {diag!r}"
        )
        assert "inconclusive" in low
        assert "10469428.00" in diag, (
            "the ORIGINAL failing order's own error (with the real "
            "required/available figures) must be preserved, not dropped"
        )

    @pytest.mark.asyncio
    async def test_genuine_margin_keyword_failure_still_says_margin_shortfall(self):
        """Regression guard for (b) inside `diagnose_live_failure`
        itself — unchanged behaviour for a plain, untyped exception
        whose text genuinely describes a margin problem."""
        stub = MagicMock()
        stub.broker_id = "zerodha_kite"
        stub.normalise_qty.side_effect = lambda _exch, qty, _ls: qty
        stub.basket_order_margins.side_effect = Exception(
            "Insufficient funds for this order"
        )
        order = {
            "exchange": "MCX", "symbol": "GOLD26OCT146000PE", "side": "BUY",
            "qty": 100, "order_type": "LIMIT", "product": "NRML", "price": 5116.0,
        }
        diag = await diagnose_live_failure(stub, order, "Insufficient funds")
        assert diag.startswith("margin shortfall")


class TestAccountCodeMaskedInMarginDiagnostics:
    """(d) the account code is masked before it reaches any caller-
    facing diagnostics/message."""

    @pytest.mark.asyncio
    async def test_preflight_check_margin_inconclusive_diag_masks_account(self):
        broker, mock_client = _real_remote_broker_raising_connect_timeout("ZG0790")
        with patch("backend.brokers.client.remote_broker._get_client",
                    return_value=mock_client):
            with pytest.raises(BrokerNetworkError) as exc_info:
                broker.basket_order_margins([{"exchange": "MCX"}])

        _, diag = await _preflight_check_margin(
            exc_info.value, _MARGINS_RES_OK, "commodity", "ZG0790",
            "GOLD26OCT146000PE", 100, loop=None, exchange="MCX",
            lot_size=100, margin_ctx=_MARGIN_CTX,
        )

        inconclusive_text = diag.get("margin_check_inconclusive") or ""
        assert "ZG0790" not in inconclusive_text, (
            f"the raw account code must never reach preflight "
            f"diagnostics unmasked, got: {inconclusive_text!r}"
        )

    @pytest.mark.asyncio
    async def test_preflight_check_margin_shortfall_reason_masks_account(self):
        """A genuine confirmed shortfall surfaced through RemoteBroker
        (whose own wrapper message embeds the raw account code) must
        have that code masked in the blocker's `reason`/`data` fields —
        this is the REAL, already-confirmed-shortfall path, not the
        new inconclusive path, so masking must not have been skipped
        here either."""
        broker, mock_client = _real_remote_broker_with_ok_false(
            "ZG0790",
            error="Insufficient funds. Margin required: 650000.00.",
            error_type="BrokerInputError",
        )
        with patch("backend.brokers.client.remote_broker._get_client",
                    return_value=mock_client):
            with pytest.raises(BrokerInputError) as exc_info:
                broker.basket_order_margins([{"exchange": "MCX"}])

        blockers, _ = await _preflight_check_margin(
            exc_info.value, _MARGINS_RES_OK, "commodity", "ZG0790",
            "GOLD26OCT146000PE", 100, loop=None, exchange="MCX",
            lot_size=100, margin_ctx=_MARGIN_CTX,
        )

        shortfall_blockers = [b for b in blockers if b["code"] == "MARGIN_SHORTFALL"]
        assert shortfall_blockers, "expected a confirmed shortfall blocker"
        blocker = shortfall_blockers[0]
        assert "ZG0790" not in blocker["reason"], (
            f"the raw account code leaked into the blocker reason: "
            f"{blocker['reason']!r}"
        )
        assert "ZG0790" not in blocker["data"]["broker_error"], (
            f"the raw account code leaked into blocker data: "
            f"{blocker['data']['broker_error']!r}"
        )

    @pytest.mark.asyncio
    async def test_diagnose_live_failure_masks_account_in_rpc_infra_message(self):
        broker, mock_client = _real_remote_broker_raising_connect_timeout("ZG0790")
        stub = MagicMock()
        stub.broker_id = "zerodha_kite"
        stub.normalise_qty.side_effect = lambda _exch, qty, _ls: qty
        stub.basket_order_margins = broker.basket_order_margins
        order = {
            "exchange": "MCX", "symbol": "GOLD26OCT146000PE", "side": "BUY",
            "qty": 100, "order_type": "LIMIT", "product": "NRML", "price": 5116.0,
        }

        with patch("backend.brokers.client.remote_broker._get_client",
                    return_value=mock_client):
            diag = await diagnose_live_failure(broker=stub, order=order, kite_error="")

        assert "ZG0790" not in diag, (
            f"the raw account code must never reach diagnose_live_failure's "
            f"returned message unmasked, got: {diag!r}"
        )

    @pytest.fixture(autouse=True)
    def _patch_lot_size_for_class(self, monkeypatch):
        async def _fake_lot_size(_exch, _sym):
            return 1
        monkeypatch.setattr(
            "backend.brokers.adapters.kite.get_lot_size", _fake_lot_size,
        )
