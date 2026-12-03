"""Tests for KiteBroker adapter and Kite qty translation functions."""

import pytest
from unittest.mock import MagicMock, create_autospec, patch

from kiteconnect import KiteConnect

from backend.brokers.adapters.kite import (
    KiteBroker,
    _kite_exc,
    to_kite_qty,
    from_kite_qty,
)
from backend.brokers.errors import (
    BrokerError,
    BrokerAuthError,
    BrokerNetworkError,
    BrokerOrderError,
    BrokerInputError,
)


class TestKiteExceptionMapping:
    """Test _kite_exc exception mapping."""

    def test_token_exception_maps_to_auth_error(self):
        """TokenException → BrokerAuthError."""
        mock_exc = MagicMock()
        mock_exc.__class__.__name__ = "TokenException"
        mock_exc.__str__ = MagicMock(return_value="token invalid")

        result = _kite_exc(mock_exc)
        assert isinstance(result, BrokerAuthError)
        assert result.broker == "zerodha_kite"
        assert result.code == "TokenException"

    def test_network_exception_maps_to_network_error(self):
        """NetworkException → BrokerNetworkError."""
        mock_exc = MagicMock()
        mock_exc.__class__.__name__ = "NetworkException"
        mock_exc.__str__ = MagicMock(return_value="connection timeout")

        result = _kite_exc(mock_exc)
        assert isinstance(result, BrokerNetworkError)
        assert result.code == "NetworkException"

    def test_order_exception_maps_to_order_error(self):
        """OrderException → BrokerOrderError."""
        mock_exc = MagicMock()
        mock_exc.__class__.__name__ = "OrderException"
        mock_exc.__str__ = MagicMock(return_value="order rejected")

        result = _kite_exc(mock_exc)
        assert isinstance(result, BrokerOrderError)
        assert result.code == "OrderException"

    def test_input_exception_maps_to_input_error(self):
        """InputException → BrokerInputError."""
        mock_exc = MagicMock()
        mock_exc.__class__.__name__ = "InputException"
        mock_exc.__str__ = MagicMock(return_value="invalid symbol")

        result = _kite_exc(mock_exc)
        assert isinstance(result, BrokerInputError)
        assert result.code == "InputException"

    def test_data_exception_maps_to_network_error(self):
        """DataException → BrokerNetworkError (raised by Kite for 502/503)."""
        mock_exc = MagicMock()
        mock_exc.__class__.__name__ = "DataException"
        mock_exc.__str__ = MagicMock(return_value="invalid data")

        result = _kite_exc(mock_exc)
        assert isinstance(result, BrokerNetworkError)

    def test_general_exception_maps_to_broker_error(self):
        """GeneralException → BrokerError."""
        mock_exc = MagicMock()
        mock_exc.__class__.__name__ = "GeneralException"
        mock_exc.__str__ = MagicMock(return_value="unknown error")

        result = _kite_exc(mock_exc)
        assert isinstance(result, BrokerError)
        assert result.code == "GeneralException"

    def test_unmapped_exception_maps_to_broker_error(self):
        """Unmapped exception types → BrokerError."""
        mock_exc = MagicMock()
        mock_exc.__class__.__name__ = "UnknownException"
        mock_exc.__str__ = MagicMock(return_value="unknown")

        result = _kite_exc(mock_exc)
        assert isinstance(result, BrokerError)
        assert result.code == "UnknownException"


class TestKiteQtyTranslation:
    """Test to_kite_qty and from_kite_qty."""

    def test_from_kite_qty_mcx_multiplies(self):
        """from_kite_qty: MCX converts lots back to contracts."""
        # Kite reports MCX CRUDEOIL qty in lots
        assert from_kite_qty("MCX", 2, 100) == 200

    def test_from_kite_qty_nse_passthrough(self):
        """from_kite_qty: NSE passes through unchanged."""
        assert from_kite_qty("NSE", 50, 1) == 50
        assert from_kite_qty("NSE", 10, 50) == 10

    def test_from_kite_qty_nfo_passthrough(self):
        """from_kite_qty: NFO passes through unchanged."""
        assert from_kite_qty("NFO", 100, 50) == 100

    def test_from_kite_qty_nco_multiplies(self):
        """from_kite_qty: NCO also multiplies like MCX."""
        assert from_kite_qty("NCO", 1, 100) == 100

    def test_from_kite_qty_zero_lot_size(self):
        """from_kite_qty: zero lot_size passes through."""
        assert from_kite_qty("MCX", 100, 0) == 100

    def test_from_kite_qty_zero_qty(self):
        """from_kite_qty: zero qty returns zero."""
        assert from_kite_qty("MCX", 0, 100) == 0

    def test_to_kite_qty_mcx_divides(self):
        """to_kite_qty: MCX contracts convert to lots."""
        # 200 contracts / 100 lot_size = 2 lots
        assert to_kite_qty("MCX", 200, 100) == 2

    def test_to_kite_qty_nse_passthrough(self):
        """to_kite_qty: NSE unchanged."""
        assert to_kite_qty("NSE", 50, 1) == 50

    def test_to_kite_qty_nfo_passthrough(self):
        """to_kite_qty: NFO unchanged."""
        assert to_kite_qty("NFO", 1000, 50) == 1000

    def test_to_kite_qty_sub_lot_size_raises(self):
        """to_kite_qty: qty < lot_size raises (C7 fix, 2026-09) — Kite
        accepts a sub-lot qty AS LOTS (silent oversize), so it must be
        refused rather than passed through unchanged."""
        with pytest.raises(ValueError, match="QTY-GUARD"):
            to_kite_qty("MCX", 50, 100)

    def test_to_kite_qty_mcx_zero_lot_size_raises(self):
        """to_kite_qty: MCX with lot_size=0 raises ValueError."""
        with pytest.raises(ValueError, match="lot_size=0"):
            to_kite_qty("MCX", 100, 0)

    def test_to_kite_qty_mcx_lot_size_one_raises(self):
        """to_kite_qty: MCX with lot_size=1 raises ValueError."""
        with pytest.raises(ValueError, match="lot_size=1"):
            to_kite_qty("MCX", 100, 1)

    def test_to_kite_qty_nco_zero_lot_size_raises(self):
        """to_kite_qty: NCO with lot_size=0 raises ValueError."""
        with pytest.raises(ValueError, match="lot_size=0"):
            to_kite_qty("NCO", 100, 0)

    def test_to_kite_qty_nse_zero_lot_size_ok(self):
        """to_kite_qty: NSE with lot_size=0 is allowed (no-op)."""
        assert to_kite_qty("NSE", 50, 0) == 50

    def test_to_kite_qty_minimum_one_lot(self):
        """to_kite_qty: division rounds to minimum 1 lot."""
        # 100 contracts / 100 lot_size = 1 lot
        assert to_kite_qty("MCX", 100, 100) == 1

    def test_to_kite_qty_nco_divides(self):
        """to_kite_qty: NCO also divides."""
        assert to_kite_qty("NCO", 100, 100) == 1


class TestKiteBrokerInit:
    """Test KiteBroker initialization."""

    def test_kite_broker_init(self):
        """KiteBroker initializes with a mocked KiteConnection."""
        mock_conn = MagicMock()
        mock_conn.account = "ZG0790"

        broker = KiteBroker(mock_conn)
        assert broker._conn is mock_conn
        assert broker._last_req == {}
        assert broker._last_resp == {}

    def test_kite_broker_account_property(self):
        """KiteBroker.account returns connection account."""
        mock_conn = MagicMock()
        mock_conn.account = "ZG0790"

        broker = KiteBroker(mock_conn)
        assert broker.account == "ZG0790"

    def test_kite_broker_broker_id(self):
        """KiteBroker.broker_id returns 'zerodha_kite'."""
        mock_conn = MagicMock()
        broker = KiteBroker(mock_conn)
        assert broker.broker_id == "zerodha_kite"

    def test_kite_broker_last_request_debug(self):
        """KiteBroker.last_request_debug returns request+response."""
        mock_conn = MagicMock()
        broker = KiteBroker(mock_conn)
        broker._last_req = {"method": "POST"}
        broker._last_resp = {"status": 200}

        debug = broker.last_request_debug()
        assert debug["request"] == {"method": "POST"}
        assert debug["response"] == {"status": 200}


class TestKiteBrokerQtyTranslate:
    """Test KiteBroker.translate_qty and normalise_qty."""

    def test_kite_broker_translate_qty_mcx(self):
        """KiteBroker.translate_qty for MCX divides."""
        mock_conn = MagicMock()
        broker = KiteBroker(mock_conn)
        # to_kite_qty is called, which divides for MCX
        assert broker.translate_qty("MCX", 100, 100) == 1

    def test_kite_broker_translate_qty_nse(self):
        """KiteBroker.translate_qty for NSE passes through."""
        mock_conn = MagicMock()
        broker = KiteBroker(mock_conn)
        assert broker.translate_qty("NSE", 50, 1) == 50

    def test_kite_broker_normalise_qty_alias(self):
        """KiteBroker.normalise_qty calls translate_qty."""
        mock_conn = MagicMock()
        broker = KiteBroker(mock_conn)
        assert broker.normalise_qty("MCX", 100, 100) == broker.translate_qty("MCX", 100, 100)


class TestKiteBrokerPlaceOrder:
    """Test KiteBroker.place_order qty ceiling guards."""

    def test_place_order_mcx_under_ceiling(self):
        """place_order: MCX qty < 50 goes through."""
        mock_conn = MagicMock()
        mock_kite = MagicMock()
        mock_kite.place_order = MagicMock(return_value="order_123")
        mock_conn.get_kite_conn = MagicMock(return_value=mock_kite)

        broker = KiteBroker(mock_conn)
        result = broker.place_order(
            exchange="MCX",
            tradingsymbol="CRUDEOIL25MAR",
            quantity=10,
            transaction_type="BUY",
            order_type="MARKET",
            product="MIS",
        )
        assert result == "order_123"

    def test_place_order_mcx_exceeds_ceiling_new_order(self):
        """place_order: MCX qty > 50 raises for new orders."""
        mock_conn = MagicMock()
        broker = KiteBroker(mock_conn)

        with pytest.raises(ValueError, match="50-lot"):
            broker.place_order(
                exchange="MCX",
                tradingsymbol="CRUDEOIL25MAR",
                quantity=100,
                transaction_type="BUY",
                order_type="MARKET",
                product="MIS",
            )

    def test_place_order_mcx_exceeds_ceiling_close_allowed(self):
        """place_order: MCX qty > 50 allowed for close orders."""
        mock_conn = MagicMock()
        mock_kite = MagicMock()
        mock_kite.place_order = MagicMock(return_value="order_456")
        mock_conn.get_kite_conn = MagicMock(return_value=mock_kite)

        broker = KiteBroker(mock_conn)
        result = broker.place_order(
            intent="close",
            exchange="MCX",
            tradingsymbol="CRUDEOIL25MAR",
            quantity=100,
            transaction_type="SELL",
            order_type="MARKET",
            product="MIS",
        )
        assert result == "order_456"

    def test_place_order_nfo_under_ceiling(self):
        """place_order: NFO qty < 50000 goes through."""
        mock_conn = MagicMock()
        mock_kite = MagicMock()
        mock_kite.place_order = MagicMock(return_value="order_789")
        mock_conn.get_kite_conn = MagicMock(return_value=mock_kite)

        broker = KiteBroker(mock_conn)
        result = broker.place_order(
            exchange="NFO",
            tradingsymbol="NIFTY25MAR25000CE",
            quantity=10000,
            transaction_type="BUY",
            order_type="MARKET",
            product="MIS",
        )
        assert result == "order_789"

    def test_place_order_nfo_exceeds_ceiling_new_order(self):
        """place_order: NFO qty > 50000 raises for new orders."""
        mock_conn = MagicMock()
        broker = KiteBroker(mock_conn)

        with pytest.raises(ValueError, match="50000"):
            broker.place_order(
                exchange="NFO",
                tradingsymbol="NIFTY25MAR25000CE",
                quantity=100000,
                transaction_type="BUY",
                order_type="MARKET",
                product="MIS",
            )

    def test_place_order_nfo_exceeds_ceiling_close_allowed(self):
        """place_order: NFO qty > 50000 allowed for close orders."""
        mock_conn = MagicMock()
        mock_kite = MagicMock()
        mock_kite.place_order = MagicMock(return_value="order_999")
        mock_conn.get_kite_conn = MagicMock(return_value=mock_kite)

        broker = KiteBroker(mock_conn)
        result = broker.place_order(
            intent="close",
            exchange="NFO",
            tradingsymbol="NIFTY25MAR25000CE",
            quantity=100000,
            transaction_type="SELL",
            order_type="MARKET",
            product="MIS",
        )
        assert result == "order_999"


class TestKiteBrokerBasketOrderMargins:
    """2026-12 real-money audit fix: `basket_order_margins` now wraps the
    raw kiteconnect SDK exception via `_kite_exc`, the same way
    `place_order` already does — a raw kiteconnect SDK exception
    (`NetworkException`, `TokenException`, ...) must not cross the
    conn_service RPC boundary as an unrecognised, unmapped exception
    class. Without this, `RemoteBroker._call` (backend/brokers/client/
    remote_broker.py) sees only `type(e).__name__` for an UNWRAPPED
    exception, which is never one of the Broker* type names its own
    `_ERROR_TYPE_MAP` recognises, so a genuine Kite-side network/auth
    failure would be misreported as a generic, untyped `BrokerError`
    instead of `BrokerNetworkError`/`BrokerAuthError` — exactly the
    distinction the preflight margin-gate classifier
    (actions_preflight.py:_pf_margin_exception_is_rpc_infra_failure)
    needs to tell "no real margin answer" apart from "broker answered."
    """

    @staticmethod
    def _fake_sdk_exc(class_name: str, message: str) -> Exception:
        """A real Exception INSTANCE (so `mock.side_effect` actually
        raises it, not calls it) whose class is dynamically named to
        match a real kiteconnect SDK exception class name — exercises
        `_kite_exc`'s `type(e).__name__` lookup exactly like the real
        SDK would, without needing a live kiteconnect error."""
        cls = type(class_name, (Exception,), {})
        return cls(message)

    def test_network_exception_is_wrapped_as_broker_network_error(self):
        mock_conn = MagicMock()
        mock_kite = MagicMock()
        mock_kite.basket_order_margins = MagicMock(
            side_effect=self._fake_sdk_exc(
                "NetworkException", "Network error since response code is None",
            )
        )
        mock_conn.get_kite_conn = MagicMock(return_value=mock_kite)
        broker = KiteBroker(mock_conn)

        with pytest.raises(BrokerNetworkError) as exc_info:
            broker.basket_order_margins([{"exchange": "MCX", "tradingsymbol": "GOLD26OCT146000PE"}])
        assert "Network error" in str(exc_info.value)

    def test_token_exception_is_wrapped_as_broker_auth_error(self):
        mock_conn = MagicMock()
        mock_kite = MagicMock()
        mock_kite.basket_order_margins = MagicMock(
            side_effect=self._fake_sdk_exc(
                "TokenException", "Incorrect api_key or access_token",
            )
        )
        mock_conn.get_kite_conn = MagicMock(return_value=mock_kite)
        broker = KiteBroker(mock_conn)

        with pytest.raises(BrokerAuthError):
            broker.basket_order_margins([{"exchange": "NFO"}])

    def test_genuine_margin_shortfall_is_wrapped_as_broker_input_error_text_preserved(self):
        """A REAL margin-shortfall exception (Kite's `InputException`,
        confirmed shape from CLAUDE.md's live-incident text) must still
        surface as `BrokerInputError` with the real figures intact — the
        wrapping must never swallow or alter genuine margin-shortfall
        content."""
        mock_conn = MagicMock()
        mock_kite = MagicMock()
        mock_kite.basket_order_margins = MagicMock(
            side_effect=self._fake_sdk_exc(
                "InputException",
                "Insufficient funds. Margin required: 10469428.00. "
                "Margin available: 10333759.74.",
            )
        )
        mock_conn.get_kite_conn = MagicMock(return_value=mock_kite)
        broker = KiteBroker(mock_conn)

        with pytest.raises(BrokerInputError) as exc_info:
            broker.basket_order_margins([{"exchange": "MCX"}])
        assert "10469428.00" in str(exc_info.value)

    def test_success_passes_through_unwrapped(self):
        mock_conn = MagicMock()
        mock_kite = MagicMock()
        mock_kite.basket_order_margins = MagicMock(return_value=[{"total": 400000.0}])
        mock_conn.get_kite_conn = MagicMock(return_value=mock_kite)
        broker = KiteBroker(mock_conn)

        result = broker.basket_order_margins([{"exchange": "NFO"}])
        assert result == [{"total": 400000.0}]


class TestKiteBrokerCancelOrder:
    """Regression coverage for the 2026-10-01 prod incident (AlgoOrder #1119,
    CRUDEOIL26OCT8400CE / MCX): chase.py's cancel-and-replace flow calls
    `broker.cancel_order(order_id, variety=..., exchange=...)` universally
    across brokers (Groww's adapter genuinely needs `exchange` to resolve
    the correct segment). KiteConnect.cancel_order() does NOT accept an
    `exchange` kwarg — forwarding it raised "unexpected keyword argument
    'exchange'" and aborted the cancel.

    These tests build the adapter against `create_autospec(KiteConnect,
    instance=True)` instead of a hand-rolled `MagicMock()` fake, so the
    mock enforces the REAL SDK signature (`variety, order_id,
    parent_order_id=None`) — a plain MagicMock would silently accept any
    kwarg and hide this exact bug class, which is what let it reach prod
    undetected.
    """

    def _broker_with_autospec_sdk(self):
        mock_conn = MagicMock()
        # instance=True autospecs the bound-method signatures (no `self`),
        # so calling with a kwarg the real SDK doesn't accept raises the
        # exact TypeError prod hit.
        mock_kite = create_autospec(KiteConnect, instance=True)
        mock_kite.cancel_order.return_value = "order_cxl_1"
        mock_conn.get_kite_conn = MagicMock(return_value=mock_kite)
        broker = KiteBroker(mock_conn)
        return broker, mock_kite

    def test_cancel_order_with_exchange_kwarg_does_not_raise(self):
        """Exact prod call shape: chase.py passes exchange= for an MCX
        cancel on a Kite account. Must not raise TypeError against the
        real KiteConnect.cancel_order signature."""
        broker, mock_kite = self._broker_with_autospec_sdk()

        result = broker.cancel_order(
            "251001000000000", variety="regular", exchange="MCX"
        )

        assert result == "order_cxl_1"
        # exchange must never reach the real SDK call — only variety/
        # order_id/parent_order_id are valid for KiteConnect.cancel_order.
        mock_kite.cancel_order.assert_called_once_with(
            order_id="251001000000000", variety="regular"
        )

    def test_cancel_order_without_exchange_kwarg(self):
        """Plain cancel (no exchange passed) still works unchanged."""
        broker, mock_kite = self._broker_with_autospec_sdk()

        result = broker.cancel_order("251001000000001", variety="regular")

        assert result == "order_cxl_1"
        mock_kite.cancel_order.assert_called_once_with(
            order_id="251001000000001", variety="regular"
        )

    def test_cancel_order_forwards_parent_order_id(self):
        """parent_order_id IS a real SDK param (multi-leg orders) and
        must still be forwarded."""
        broker, mock_kite = self._broker_with_autospec_sdk()

        broker.cancel_order(
            "251001000000002",
            variety="regular",
            exchange="NFO",
            parent_order_id="251001000000099",
        )

        mock_kite.cancel_order.assert_called_once_with(
            order_id="251001000000002",
            variety="regular",
            parent_order_id="251001000000099",
        )

    def test_cancel_order_unknown_kwarg_dropped_silently(self):
        """Any other unrecognised kwarg (not just exchange) must also be
        dropped rather than forwarded, since the real SDK signature is
        fixed and any stray kwarg would raise the same TypeError class."""
        broker, mock_kite = self._broker_with_autospec_sdk()

        broker.cancel_order(
            "251001000000003", variety="regular", tradingsymbol="FOO"
        )

        mock_kite.cancel_order.assert_called_once_with(
            order_id="251001000000003", variety="regular"
        )


class TestKiteBrokerModifyOrder:
    """Regression coverage for the same bug class as TestKiteBrokerCancelOrder
    above, found in KiteBroker.modify_order(): actions_live.py's
    `_action_live_modify_order` (the agent-action modify path) injects
    `exchange=` into kwargs universally across brokers (Groww's modify_order
    genuinely needs it to resolve the correct segment) before calling
    `broker.modify_order(order_id, variety=variety, **kwargs)`. The real
    KiteConnect.modify_order() signature (`variety, order_id,
    parent_order_id=None, quantity=None, price=None, order_type=None,
    trigger_price=None, validity=None, disclosed_quantity=None`) has no
    `exchange` param, so this was a live latent crash for any agent-action
    modify of a Kite order that didn't already happen to omit `exchange`.

    Same `create_autospec(KiteConnect, instance=True)` pattern as
    TestKiteBrokerCancelOrder so the mock enforces the real installed SDK's
    signature rather than a hand-rolled fake that would silently accept any
    kwarg and hide this exact bug class again.
    """

    def _broker_with_autospec_sdk(self):
        mock_conn = MagicMock()
        mock_kite = create_autospec(KiteConnect, instance=True)
        mock_kite.modify_order.return_value = "order_mod_1"
        mock_conn.get_kite_conn = MagicMock(return_value=mock_kite)
        broker = KiteBroker(mock_conn)
        return broker, mock_kite

    def test_modify_order_with_exchange_kwarg_does_not_raise(self):
        """Exact prod call shape: actions_live.py passes exchange= for an
        agent-action modify on a Kite order. Must not raise TypeError
        against the real KiteConnect.modify_order signature."""
        broker, mock_kite = self._broker_with_autospec_sdk()

        result = broker.modify_order(
            "251001000000010", variety="regular", exchange="MCX", price=105.5
        )

        assert result == "order_mod_1"
        # exchange must never reach the real SDK call.
        mock_kite.modify_order.assert_called_once_with(
            order_id="251001000000010", variety="regular", price=105.5
        )

    def test_modify_order_without_exchange_kwarg(self):
        """Baseline: plain modify (no exchange passed) still works
        unchanged."""
        broker, mock_kite = self._broker_with_autospec_sdk()

        result = broker.modify_order(
            "251001000000011", variety="regular", price=200.0
        )

        assert result == "order_mod_1"
        mock_kite.modify_order.assert_called_once_with(
            order_id="251001000000011", variety="regular", price=200.0
        )

    def test_modify_order_forwards_all_real_sdk_params(self):
        """All real SDK params (quantity/price/order_type/trigger_price/
        validity/disclosed_quantity/parent_order_id) must still pass
        through correctly, even alongside a stray exchange= kwarg."""
        broker, mock_kite = self._broker_with_autospec_sdk()

        broker.modify_order(
            "251001000000012",
            variety="regular",
            exchange="NFO",
            parent_order_id="251001000000098",
            quantity=50,
            price=150.25,
            order_type="LIMIT",
            trigger_price=149.0,
            validity="DAY",
            disclosed_quantity=10,
        )

        mock_kite.modify_order.assert_called_once_with(
            order_id="251001000000012",
            variety="regular",
            parent_order_id="251001000000098",
            quantity=50,
            price=150.25,
            order_type="LIMIT",
            trigger_price=149.0,
            validity="DAY",
            disclosed_quantity=10,
        )

    def test_modify_order_unknown_kwarg_dropped_silently(self):
        """Any other unrecognised kwarg (not just exchange) must also be
        dropped rather than forwarded, since the real SDK signature is
        fixed and any stray kwarg would raise the same TypeError class."""
        broker, mock_kite = self._broker_with_autospec_sdk()

        broker.modify_order(
            "251001000000013", variety="regular", tradingsymbol="FOO"
        )

        mock_kite.modify_order.assert_called_once_with(
            order_id="251001000000013", variety="regular"
        )
