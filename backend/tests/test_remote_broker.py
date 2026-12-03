"""Tests for RemoteBroker and conn_service routes.

Coverage:
  • RemoteBroker._call() — UDS HTTP POST dispatch
  • Error handling — network errors → RuntimeError, {ok: false} → RuntimeError
  • historical_data() — datetime formatting, date string parsing
  • holidays() — set coercion from list
  • verify_postback() — HMAC dispatch
  • Conn_service routes — POST /internal/broker/{acct}/call/{method}
"""

import json
from datetime import datetime, date
from unittest.mock import patch, MagicMock, AsyncMock
import pytest
import httpx

from backend.brokers.errors import BrokerError, BrokerNetworkError
from backend.brokers.client.remote_broker import (
    RemoteBroker,
    verify_postback,
    list_remote_accounts,
    fetch_access_token,
)


class MockHTTPTransport(httpx.BaseTransport):
    """Mock UDS transport for testing RemoteBroker."""

    def __init__(self, handler_fn):
        self.handler_fn = handler_fn

    def handle_request(self, request):
        """Sync transport handler."""
        response = self.handler_fn(request)
        return response


class TestRemoteBrokerCall:
    """RemoteBroker._call() — UDS dispatch."""

    def test_call_dispatches_post_to_internal_endpoint(self):
        """_call() POSTs to /internal/broker/{account}/call/{method}."""
        intercepted_requests = []

        def mock_handler(request):
            intercepted_requests.append({
                "method": request.method,
                "url": str(request.url),
                "body": request.content,
            })
            return httpx.Response(200, json={"ok": True, "result": {"data": "test"}})

        broker = RemoteBroker("ZG0790", broker_id="zerodha_kite")
        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                json=lambda: {"ok": True, "result": {"data": "test"}}
            )

            result = broker._call("holdings")
            mock_client.post.assert_called_once()

            # Check the URL includes account and method
            call_args = mock_client.post.call_args
            assert "ZG0790" in call_args[0][0]
            assert "holdings" in call_args[0][0]

    def test_call_includes_args_and_kwargs(self):
        """_call() includes args and kwargs in JSON body."""
        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                json=lambda: {"ok": True, "result": []}
            )

            broker._call("place_order", "BUY", quantity=10, price=100.0)

            # Check the body included args and kwargs
            call_args = mock_client.post.call_args
            body = call_args[1]["json"]
            assert body["args"] == ["BUY"]
            assert body["kwargs"] == {"quantity": 10, "price": 100.0}

    def test_call_raises_on_network_error(self):
        """_call() raises BrokerNetworkError on transport error."""
        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.side_effect = httpx.ConnectError("UDS unreachable")

            with pytest.raises(BrokerNetworkError, match="conn_service unreachable"):
                broker._call("holdings")

    def test_call_raises_on_ok_false(self):
        """_call() raises BrokerError when response has ok=false."""
        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                json=lambda: {"ok": False, "error": "Account not found"}
            )

            with pytest.raises(BrokerError, match="Account not found"):
                broker._call("holdings")

    def test_call_raises_on_http_error(self):
        """_call() raises BrokerNetworkError on HTTP error status."""
        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_response = MagicMock()
            mock_response.is_success = False
            mock_response.json.return_value = {"error": "connection refused"}
            mock_client.post.return_value = mock_response

            with pytest.raises(BrokerNetworkError):
                broker._call("holdings")

    def test_call_returns_result_field(self):
        """_call() returns the 'result' field from response."""
        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                json=lambda: {"ok": True, "result": {"account_id": "ZG0790", "name": "Test"}}
            )

            result = broker._call("profile")
            assert result == {"account_id": "ZG0790", "name": "Test"}

    def test_call_tags_transport_failure_with_rpc_transport_failure_flag(self):
        """2026-12 real-money audit fix: a genuine conn_service RPC/
        transport failure (timeout, connection drop, 5xx) must be
        tagged `_rpc_transport_failure = True` on the raised
        `BrokerNetworkError`, distinct from a real broker-returned
        answer — so a caller-side classifier (e.g. actions_preflight.py's
        margin-shortfall gate) can tell "no real answer at all" apart
        from "the broker answered" WITHOUT reading the message text
        (which, for `basket_order_margins`, always contains the word
        "margin" purely because that's the method's own name)."""
        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.side_effect = httpx.ConnectTimeout("conn_service timed out")

            with pytest.raises(BrokerNetworkError) as exc_info:
                broker._call("basket_order_margins", [{"exchange": "MCX"}])

        assert exc_info.value._rpc_transport_failure is True

    def test_call_ok_false_payload_tags_broker_message_type_and_method(self):
        """2026-12 real-money audit fix: the `{ok: false}` branch must
        preserve the broker's own UN-prefixed error text/type on the
        raised exception (`_rpc_broker_message`/`_rpc_error_type`/
        `_rpc_method`), separate from the wrapper's own message (which
        embeds the method name, e.g. "ZG0790.basket_order_margins
        failed: ..."). A caller-side keyword classifier should scan the
        un-prefixed text, never the wrapper's own wording, so the
        method name can never contaminate the classification."""
        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                is_success=True,
                json=lambda: {
                    "ok": False,
                    "error": "Gateway timed out talking to Kite",
                    "error_type": "BrokerNetworkError",
                },
            )

            with pytest.raises(BrokerNetworkError) as exc_info:
                broker._call("basket_order_margins", [{"exchange": "MCX"}])

        exc = exc_info.value
        assert exc._rpc_broker_message == "Gateway timed out talking to Kite"
        assert exc._rpc_error_type == "BrokerNetworkError"
        assert exc._rpc_method == "basket_order_margins"
        # `_rpc_transport_failure` must NEVER be set on this branch — it
        # is exclusive to the httpx.HTTPError (true transport) path.
        assert not getattr(exc, "_rpc_transport_failure", False)

    def test_call_ok_false_payload_with_margin_shortfall_error_type_is_not_network(self):
        """A genuine broker-reported margin-shortfall answer (mapped to
        `BrokerInputError`, as Kite's real `InputException` is) must
        never carry `_rpc_transport_failure` and is NOT one of the
        network/auth/rate-limit types — the real-detection path through
        this exception must remain intact."""
        from backend.brokers.errors import BrokerInputError

        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                is_success=True,
                json=lambda: {
                    "ok": False,
                    "error": "Insufficient funds. Margin required: 650000.00.",
                    "error_type": "BrokerInputError",
                },
            )

            with pytest.raises(BrokerInputError) as exc_info:
                broker._call("basket_order_margins", [{"exchange": "MCX"}])

        exc = exc_info.value
        assert exc._rpc_broker_message == "Insufficient funds. Margin required: 650000.00."
        assert not getattr(exc, "_rpc_transport_failure", False)

    def test_call_uses_shared_default_timeout_when_no_override(self):
        """_call() with no `_rpc_timeout` passes the shared `_TIMEOUT`
        default to the httpx client — unchanged behaviour for every
        existing (fast, interactive) broker call."""
        from backend.brokers.client.remote_broker import _TIMEOUT
        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                json=lambda: {"ok": True, "result": []},
            )
            broker._call("holdings")
            call_kwargs = mock_client.post.call_args[1]
            assert call_kwargs["timeout"] is _TIMEOUT

    def test_call_rpc_timeout_override_reaches_httpx_post(self):
        """2026-11-27 fix (Fix 3) — an explicit `_rpc_timeout=` kwarg on
        `_call()` must override the shared default on the ACTUAL
        httpx `.post()` call, not merely be accepted and dropped."""
        broker = RemoteBroker("DH3747", broker_id="dhan")
        custom_timeout = httpx.Timeout(300.0, connect=5.0)

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                json=lambda: {"ok": True, "result": []},
            )
            broker._call(
                "trade_history", from_date="2026-04-01", to_date="2026-04-30",
                _rpc_timeout=custom_timeout,
            )
            call_kwargs = mock_client.post.call_args[1]
            assert call_kwargs["timeout"] is custom_timeout
            # `_rpc_timeout` itself must never leak into the RPC body's
            # own forwarded kwargs — it's a local-only override.
            assert "_rpc_timeout" not in call_kwargs["json"]["kwargs"]


class TestRemoteBrokerHistoricalData:
    """RemoteBroker.historical_data() — datetime formatting and parsing."""

    def test_historical_data_formats_datetime_with_time(self):
        """historical_data() formats datetime with time component."""
        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                json=lambda: {"ok": True, "result": []}
            )

            from_dt = datetime(2026, 6, 1, 9, 15, 0)
            to_dt = datetime(2026, 6, 28, 15, 30, 0)

            broker.historical_data(123456, from_dt, to_dt)

            call_args = mock_client.post.call_args
            body = call_args[1]["json"]
            args = body["args"]

            # Should format with space separator, not T
            assert args[1] == "2026-06-01 09:15:00"
            assert args[2] == "2026-06-28 15:30:00"

    def test_historical_data_formats_date_only(self):
        """historical_data() formats date-only args correctly."""
        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                json=lambda: {"ok": True, "result": []}
            )

            from_date = date(2026, 6, 1)
            to_date = date(2026, 6, 28)

            broker.historical_data(123456, from_date, to_date)

            call_args = mock_client.post.call_args
            body = call_args[1]["json"]
            args = body["args"]

            assert args[1] == "2026-06-01"
            assert args[2] == "2026-06-28"

    def test_historical_data_parses_date_strings_back_to_datetime(self):
        """historical_data() parses date strings in response back to datetime."""
        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                json=lambda: {
                    "ok": True,
                    "result": [
                        {"date": "2026-06-01 09:15:00", "open": 100, "high": 105, "low": 99, "close": 104},
                        {"date": "2026-06-02 09:15:00", "open": 104, "high": 106, "low": 103, "close": 105},
                    ]
                }
            )

            bars = broker.historical_data(123456, date(2026, 6, 1), date(2026, 6, 2))

            assert len(bars) == 2
            # Dates should be parsed back to datetime objects
            assert isinstance(bars[0]["date"], datetime)
            assert bars[0]["date"] == datetime(2026, 6, 1, 9, 15, 0)

    def test_historical_data_handles_malformed_date_string(self):
        """historical_data() leaves unparseable date strings as-is."""
        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                json=lambda: {
                    "ok": True,
                    "result": [
                        {"date": "invalid-date", "open": 100},
                    ]
                }
            )

            bars = broker.historical_data(123456, date(2026, 6, 1), date(2026, 6, 2))

            # Should leave it as string since parsing failed
            assert bars[0]["date"] == "invalid-date"


class TestRemoteBrokerHolidays:
    """RemoteBroker.holidays() — set coercion."""

    def test_holidays_coerces_list_to_set(self):
        """holidays() converts list response to set."""
        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                json=lambda: {
                    "ok": True,
                    "result": ["2026-06-15", "2026-08-15", "2026-10-02"]
                }
            )

            result = broker.holidays("NSE")

            assert isinstance(result, set)
            assert result == {"2026-06-15", "2026-08-15", "2026-10-02"}

    def test_holidays_handles_none_result(self):
        """holidays() returns empty set when result is None."""
        broker = RemoteBroker("ZG0790")

        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                json=lambda: {"ok": True, "result": None}
            )

            result = broker.holidays("NSE")
            assert result == set()


class TestVerifyPostback:
    """verify_postback() — HMAC dispatch."""

    def test_verify_postback_posts_to_endpoint(self):
        """verify_postback() POSTs to /internal/broker/{account}/verify_postback."""
        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                json=lambda: {"ok": True}
            )

            result = verify_postback(
                "ZG0790",
                order_id="123456",
                order_timestamp="1624790400",
                checksum="abcd1234",
            )

            mock_client.post.assert_called_once()
            call_args = mock_client.post.call_args
            assert "ZG0790" in call_args[0][0]
            assert "verify_postback" in call_args[0][0]

            body = call_args[1]["json"]
            assert body["order_id"] == "123456"
            assert body["checksum"] == "abcd1234"

    def test_verify_postback_returns_bool(self):
        """verify_postback() returns True when ok=True."""
        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.return_value = MagicMock(
                status_code=200,
                json=lambda: {"ok": True}
            )

            result = verify_postback("ZG0790", order_id="123", order_timestamp="456", checksum="abc")
            assert result is True

    def test_verify_postback_returns_false_on_error(self):
        """verify_postback() returns False on network error."""
        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.post.side_effect = RuntimeError("UDS error")

            result = verify_postback("ZG0790", order_id="123", order_timestamp="456", checksum="abc")
            assert result is False


class TestListRemoteAccounts:
    """list_remote_accounts() — fetch account list."""

    def test_list_remote_accounts_extracts_accounts(self):
        """list_remote_accounts() returns accounts list from response."""
        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.get.return_value = MagicMock(
                status_code=200,
                json=lambda: {
                    "accounts": [
                        {"account": "ZG0790", "broker_id": "zerodha_kite"},
                        {"account": "DH1234", "broker_id": "dhan"},
                    ]
                }
            )

            result = list_remote_accounts()

            assert len(result) == 2
            assert result[0]["account"] == "ZG0790"
            assert result[1]["broker_id"] == "dhan"

    def test_list_remote_accounts_returns_empty_on_error(self):
        """list_remote_accounts() returns [] on error."""
        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.get.side_effect = RuntimeError("UDS error")

            result = list_remote_accounts()
            assert result == []


class TestFetchAccessToken:
    """fetch_access_token() — Kite token fetch."""

    def test_fetch_access_token_returns_tuple(self):
        """fetch_access_token() returns (api_key, access_token)."""
        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.get.return_value = MagicMock(
                status_code=200,
                json=lambda: {
                    "api_key": "abc123",
                    "access_token": "token456",
                }
            )

            api_key, token = fetch_access_token("ZG0790")

            assert api_key == "abc123"
            assert token == "token456"

    def test_fetch_access_token_returns_none_tuple_on_error(self):
        """fetch_access_token() returns (None, None) on error."""
        with patch("backend.brokers.client.remote_broker._get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_get_client.return_value = mock_client
            mock_client.get.side_effect = RuntimeError("UDS error")

            api_key, token = fetch_access_token("ZG0790")

            assert api_key is None
            assert token is None
