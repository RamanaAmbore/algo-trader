"""RemoteBroker — Broker ABC implementation that proxies every call
to conn_service over UDS.

Lives in `backend.brokers.client` so it can be constructed by the main
API's `registry.get_broker(account)` when the cutover flag is on.
Downstream callers see a normal `Broker` instance; they don't know
the broker_id-to-adapter dispatch happens inside `conn_service`.

Design notes:

  • Sync. Broker ABC is sync; we use httpx.Client (not AsyncClient)
    so the existing call sites — many of which sit in
    `loop.run_in_executor(...)` thread pools — keep their model.
  • Capability lookup is local. `BrokerCapabilities` doesn't need
    a round-trip: the broker_id is enough, and `capabilities_for_
    broker_id` is a pure function. Saves a UDS hop on every
    capability-gated decision (lots of those in actions.py).
  • Errors map to RuntimeError. Conn_service returns `{ok:false,
    error}` for caught exceptions inside the broker call; we
    re-raise so existing try/except in callers keeps catching.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from backend.brokers.client.transport import CONN_SOCK
from backend.brokers.base import Broker
from backend.brokers.capabilities import (
    BrokerCapabilities,
    capabilities_for_broker_id,
)
from backend.brokers.errors import (
    BrokerAuthError,
    BrokerCapabilityError,
    BrokerInputError,
    BrokerNetworkError,
    BrokerOrderError,
    BrokerRateLimitError,
    BrokerError,
)

logger = logging.getLogger(__name__)

_TIMEOUT = httpx.Timeout(30.0, connect=5.0)

# `DhanBroker.trade_history()` (backend/brokers/adapters/dhan.py) pages
# through up to `_TRADE_HISTORY_MAX_PAGES` (200) pages inside ONE
# conn_service RPC call, throttled by the dedicated "backfill" rate
# bucket (1 call/s — see `_DHAN_RATE_LIMITER` in that module). Worst
# case that's ~200s on the Dhan-call side alone before any per-call
# network latency, well past the shared 30s default (`_TIMEOUT`) above.
# A client-side timeout there would abort this call while conn_service
# keeps paging server-side — the backfill script then records a failed
# chunk even though the data may land moments later, too late for this
# call to see it (2026-11-27 fix). Sized with margin above the
# documented worst case; kept as its own named timeout, not a bump to
# the shared `_TIMEOUT`, so every other (fast, interactive) broker call
# keeps its normal 30s failure detection.
_TRADE_HISTORY_TIMEOUT = httpx.Timeout(300.0, connect=5.0)


def _deploy_branch() -> str:
    from backend.shared.helpers.utils import config
    return str(config.get("deploy_branch", "main"))
_client = httpx.Client(
    base_url="http://conn",
    transport=httpx.HTTPTransport(uds=CONN_SOCK),
    timeout=_TIMEOUT,
)


def _get_client() -> httpx.Client:
    return _client


class RemoteBroker(Broker):
    """Proxy every Broker ABC method through conn_service UDS."""

    def __init__(self, account: str, broker_id: str = "zerodha_kite"):
        super().__init__()   # initialises _last_req / _last_resp from Broker ABC
        self._account = account
        self._broker_id = broker_id

    @property
    def account(self) -> str:
        return self._account

    @property
    def broker_id(self) -> str:
        return self._broker_id

    @property
    def capabilities(self) -> BrokerCapabilities:
        return capabilities_for_broker_id(self._broker_id)

    # ── Dispatch primitive ────────────────────────────────────────────

    def _call(
        self,
        method: str,
        *args: Any,
        _rpc_timeout: "httpx.Timeout | None" = None,
        **kwargs: Any,
    ) -> Any:
        """`_rpc_timeout`, when passed, overrides the shared `_TIMEOUT`
        for THIS call only (e.g. `trade_history()`'s `_TRADE_HISTORY_TIMEOUT`
        — see its own comment above). Deliberately not named `timeout` —
        that would collide with a genuine `timeout` kwarg a broker method
        itself might take, which this function forwards verbatim into the
        RPC body's own `kwargs`."""
        path = f"/internal/broker/{self._account}/call/{method}"
        try:
            resp = _get_client().post(
                path,
                json={"args": list(args), "kwargs": kwargs},
                headers={"X-Ramboq-Branch": _deploy_branch()},
                timeout=_rpc_timeout if _rpc_timeout is not None else _TIMEOUT,
            )
            if not resp.is_success:
                # Extract JSON error body before raise_for_status() so callers
                # see the real error message (e.g. "token expired") rather than
                # only the HTTP status code.
                try:
                    body = resp.json()
                    detail = body.get("error") or body.get("detail") or resp.text[:200]
                except Exception:
                    detail = resp.text[:200]
                raise httpx.HTTPStatusError(
                    f"conn_service error {resp.status_code}: {detail}",
                    request=resp.request,
                    response=resp,
                )
        except httpx.HTTPError as e:
            # Transport / 5xx — surface as BrokerNetworkError so existing
            # try/except in callers (broker_apis, routes/orders, etc.)
            # catches it the same way a local SDK failure would.
            #
            # 2026-12 real-money audit fix: this message string embeds
            # `method` (e.g. "...basket_order_margins: ..."), so for a
            # margin-related call the text UNAVOIDABLY contains the word
            # "margin" purely because that's the method's own name — never
            # because this RPC transport/5xx failure said anything about
            # margin. A caller-side keyword classifier (e.g.
            # `actions_preflight.py`'s margin-shortfall gate) must never
            # read this string and conclude a margin answer was confirmed.
            # `_rpc_transport_failure` tags this unambiguously at the
            # source so that classifier can route it to "inconclusive"
            # without having to guess from the message text. The
            # exception class, message and raise behaviour are otherwise
            # unchanged — callers already matching on
            # `BrokerNetworkError`/`"conn_service unreachable"` keep working.
            _net_exc = BrokerNetworkError(
                f"conn_service unreachable for {self._account}.{method}: {e}"
            )
            _net_exc._rpc_transport_failure = True
            raise _net_exc from e

        payload = resp.json() or {}
        if not payload.get("ok", False):
            # Map error_type from conn_service payload to typed BrokerError
            # subclasses so callers (circuit breaker, order handler) can
            # distinguish auth failures from rate limits from network errors
            # without parsing the error string.
            _error_msg = payload.get("error", "?")
            _error_type = payload.get("error_type", "")
            _ERROR_TYPE_MAP: dict[str, type[BrokerError]] = {
                "BrokerAuthError":       BrokerAuthError,
                "BrokerRateLimitError":  BrokerRateLimitError,
                "BrokerNetworkError":    BrokerNetworkError,
                "BrokerOrderError":      BrokerOrderError,
                "BrokerInputError":      BrokerInputError,
                "BrokerCapabilityError": BrokerCapabilityError,
                "BrokerError":           BrokerError,
            }
            _exc_cls = _ERROR_TYPE_MAP.get(_error_type, BrokerError)
            _exc = _exc_cls(f"{self._account}.{method} failed: {_error_msg}")
            if payload.get("logged"):
                # conn_service already logged this (retry-then-escalate); tell the
                # API caller not to log it again.
                _exc._recovery_logged = True
            # 2026-12 real-money audit fix: preserve the broker's own
            # un-prefixed error text/type separately from `_exc`'s own
            # message above (which, like the transport branch, embeds
            # `method` — same "basket_order_margins" hazard). A caller-
            # side keyword classifier should scan THIS text, not the
            # wrapper's own wording, so a method name never contaminates
            # the classification. `_exc_cls` itself already carries the
            # BrokerNetworkError/BrokerAuthError/BrokerRateLimitError
            # distinction whenever conn_service's own adapter call
            # wrapped its exception in one of those types (see
            # `kite.py:_kite_exc`, `basket_order_margins`).
            _exc._rpc_broker_message = _error_msg
            _exc._rpc_error_type = _error_type
            _exc._rpc_method = method
            raise _exc
        return payload.get("result")

    # ── Account state ─────────────────────────────────────────────────

    def profile(self) -> dict:
        return self._call("profile")

    def holdings(self) -> list[dict]:
        return self._call("holdings")

    def positions(self) -> dict:
        return self._call("positions")

    def margins(self, segment: str | None = None) -> dict:
        return self._call("margins", segment=segment)

    def orders(self) -> list[dict]:
        return self._call("orders")

    def order_status(self, order_id: str) -> dict:
        return self._call("order_status", order_id)

    def trades(self) -> list[dict]:
        return self._call("trades")

    def trade_history(self, from_date: str, to_date: str) -> list[dict]:
        """Dhan-only historical trade pull (added 2026-11-27 for
        `scripts/dhan_pnl_sync.py`). Forwards to the real `DhanBroker.
        trade_history()` inside conn_service — see that method's own
        docstring for the pagination contract. Raises `NotFoundException`
        -> mapped `BrokerError` (via `_call`) if the account's real
        broker_id has no such method (e.g. Kite/Groww).

        Uses `_TRADE_HISTORY_TIMEOUT` (300s), not the shared 30s
        default — see that constant's own comment (2026-11-27 fix) for
        why this one call can legitimately run far longer than every
        other (fast, interactive) broker call."""
        return self._call(
            "trade_history", from_date=from_date, to_date=to_date,
            _rpc_timeout=_TRADE_HISTORY_TIMEOUT,
        )

    def ledger_entries_raw(self, from_date: str, to_date: str) -> list[dict]:
        """Dhan-only raw (unaggregated) ledger pull (added 2026-11-27 for
        `scripts/dhan_pnl_sync.py`). Forwards to the real `DhanBroker.
        ledger_entries_raw()` inside conn_service.

        Kept on the shared 30s default, unlike `trade_history()` — this
        is a single `ledger_report` call (no pagination loop), so it
        doesn't carry the same worst-case duration."""
        return self._call("ledger_entries_raw", from_date=from_date, to_date=to_date)

    # ── Market data ───────────────────────────────────────────────────

    def ltp(self, symbols: list[str]) -> dict:
        return self._call("ltp", list(symbols))

    def quote(self, symbols: list[str]) -> dict:
        return self._call("quote", list(symbols))

    def instruments(self, exchange: str | None = None) -> list[dict]:
        return self._call("instruments", exchange)

    def historical_data(
        self,
        instrument_token: int,
        from_date: Any,
        to_date: Any,
        interval: str = "day",
    ) -> list[dict]:
        # Coerce datetime → "YYYY-MM-DD HH:MM:SS" (Kite SDK's accepted
        # string form). Plain `.isoformat()` produces "2026-06-28T00:00:00"
        # with a T separator — KiteConnect rejects it with "invalid
        # from date". `isoformat(sep=" ")` matches what the SDK expects
        # and the Dhan/Groww adapters also parse this form. Date-only
        # args (no time component) drop to YYYY-MM-DD, also accepted.
        def _fmt(d: Any) -> Any:
            if hasattr(d, "isoformat"):
                if hasattr(d, "hour"):  # datetime
                    return d.isoformat(sep=" ", timespec="seconds")
                return d.isoformat()  # date
            return d

        bars = self._call(
            "historical_data",
            int(instrument_token),
            _fmt(from_date),
            _fmt(to_date),
            interval=interval,
        )

        # Parse each bar's date string back to a datetime so downstream
        # callers (ohlcv_store DB upsert, chart bar serializers) see
        # the same shape they did when this code ran in-process.
        # Without this the asyncpg writer for ohlcv_daily chokes on
        # 'str' object has no attribute 'toordinal' for the date column.
        from datetime import datetime
        for bar in bars or []:
            raw = bar.get("date")
            if isinstance(raw, str):
                try:
                    bar["date"] = datetime.fromisoformat(raw)
                except ValueError:
                    pass  # Leave as string; downstream raises a clearer error
        return bars

    def holidays(self, exchange: str) -> set[str]:
        result = self._call("holidays", exchange)
        # conn_service coerces set→list for the wire; restore the
        # set shape callers expect.
        return set(result or [])

    def market_status(self, exchange: str) -> bool | None:
        return self._call("market_status", exchange)

    # ── Qty translation ───────────────────────────────────────────────

    def translate_qty(self, exchange: str, raw_qty: int, lot_size: int) -> int:
        # Forward to conn_service so the real Kite adapter applies the
        # contracts→lots translation for MCX/NCO. Without this override
        # the base-class no-op returns raw_qty unchanged, which then
        # triggers the adapter-layer 50-lot ceiling on the conn side.
        return self._call("translate_qty", exchange, raw_qty, lot_size)

    # ── Order entry ───────────────────────────────────────────────────

    def basket_order_margins(self, orders: list[dict]) -> list[dict]:
        return self._call("basket_order_margins", list(orders))

    def place_order(self, *, intent: str | None = None, **kwargs: Any) -> str:
        # `intent` is forwarded to conn_service so the real adapter receives
        # it and can bypass adapter-layer ceilings for close orders.
        return self._call("place_order", intent=intent, **kwargs)

    def modify_order(self, order_id: str, **kwargs: Any) -> str:
        return self._call("modify_order", order_id, **kwargs)

    def cancel_order(self, order_id: str, **kwargs: Any) -> str:
        return self._call("cancel_order", order_id, **kwargs)

    # ── GTT ───────────────────────────────────────────────────────────

    # `place_gtt`/`modify_gtt`/`validate_gtt_exchange` forwarders removed
    # (Bracket/Template-GTT removal, T3.1, 2026-11) — confirmed zero
    # callers outside the deleted `backend/api/algo/template_attach.py`.
    # `cancel_gtt`/`get_gtts` below are KEPT — `orders_gtt.py` is a
    # standalone, Bracket-independent "view/cancel any broker GTT"
    # feature.

    def cancel_gtt(self, gtt_id: str, *, exchange: str | None = None) -> str:
        return self._call("cancel_gtt", gtt_id, exchange=exchange)

    def get_gtts(self) -> list[dict]:
        return self._call("get_gtts")


# Module-level helpers — used by registry.get_broker shim and by the
# Kite postback handler.

def verify_postback(
    account: str,
    *,
    order_id: str,
    order_timestamp: str,
    checksum: str,
) -> bool:
    """Verify a Kite postback signature without disclosing api_secret
    to the main API process. Returns True/False; falls back to False
    on transport error so a stuck conn_service doesn't accept bogus
    postbacks."""
    try:
        resp = _get_client().post(
            f"/internal/broker/{account}/verify_postback",
            json={
                "order_id": str(order_id),
                "order_timestamp": str(order_timestamp),
                "checksum": str(checksum),
            },
        )
        resp.raise_for_status()
        return bool((resp.json() or {}).get("ok", False))
    except Exception as e:
        logger.warning("verify_postback (%s) failed: %s", account, e)
        return False


def fetch_access_token(account: str) -> tuple[str | None, str | None]:
    """Fetch (api_key, access_token) for a Kite account. Used by the
    main API's KiteTicker initialiser until ticker ownership moves
    into conn_service in slice 4."""
    try:
        resp = _get_client().get(f"/internal/broker/{account}/access_token")
        resp.raise_for_status()
        body = resp.json() or {}
        return body.get("api_key"), body.get("access_token")
    except Exception as e:
        logger.warning("access_token (%s) fetch failed: %s", account, e)
        return None, None


def list_remote_accounts() -> list[dict[str, str]]:
    """Snapshot of currently-loaded accounts (account, conn_cls,
    broker_id) — used by Connections.rebuild_from_db's flag-on path."""
    try:
        resp = _get_client().get("/internal/accounts")
        resp.raise_for_status()
        return (resp.json() or {}).get("accounts", []) or []
    except Exception as e:
        logger.warning("list_remote_accounts failed: %s", e)
        return []


def trigger_rebuild() -> dict[str, Any]:
    """Call POST /internal/rebuild on conn_service. Used by main API
    after /admin/brokers CRUD mutations."""
    try:
        resp = _get_client().post("/internal/rebuild")
        resp.raise_for_status()
        return resp.json() or {}
    except Exception as e:
        logger.warning("trigger_rebuild failed: %s", e)
        return {"ok": False, "error": str(e)[:200]}
