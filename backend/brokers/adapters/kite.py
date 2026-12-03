"""
Zerodha Kite implementation of the `Broker` interface.

Wraps the existing `KiteConnection` (see
`backend/brokers/connections.py`) so auth, token caching, 23 h
refresh, multi-account IPv6 binding, and the parallel-login lock all
keep working exactly as they do today — this module is a thin typed
facade over that machinery.
"""

from __future__ import annotations

from typing import Any

from backend.brokers.base import Broker, _exchange_contracts_to_wire
from backend.brokers.connections import KiteConnection
from backend.brokers.errors import (
    BrokerAuthError, BrokerNetworkError, BrokerOrderError,
    BrokerInputError, BrokerError,
)
from backend.brokers.rate_limiter import TokenBucketLimiter
from backend.shared.helpers.ramboq_logger import get_logger
# `recoverable()`'s retry/escalate decorator wraps every @recoverable call
# below (kite.orders, kite.margins, etc.). 2026-11-23 fix, live-reported:
# a provider gateway/HTML error (Zerodha's own edge returning a 502 page —
# the SDK's "Unknown Content-Type" message) now logs at INFO and never
# escalates to ERROR_AGENT, regardless of repeat count — see
# recovery.py:_is_provider_gateway_html_error for the full rationale. This
# module runs inside ramboq_conn, so a deploy that changes recovery.py's
# classification (a file outside backend/brokers/) still needs this one
# module's own CHANGED-file entry to trip deploy.sh's CONN_TOUCHED check
# and actually restart the running process — a shared-helper edit alone
# does not.
from backend.shared.helpers.recovery import recoverable
from kiteconnect.exceptions import DataException, NetworkException
from backend.shared.helpers.ssot_fetch import ssot_fetch

logger = get_logger(__name__)

# Kite Connect rate limits — https://kite.trade/docs/connect/v3/ — review on SDK upgrade
# historical data = 3 req/s per user; order placement = 10 req/s (conservative safe limit).
_KITE_RATE_LIMITER = TokenBucketLimiter({
    "history": (3, 1.0),   # 3 calls/s for historical data
    "orders":  (10, 1.0),  # 10 calls/s for order placement
    "quote":   (1, 1.0),   # 1 call/s for quote / ltp / ohlc (Kite docs)
})

# Maps kiteconnect SDK exception class names → typed BrokerError subclass.
# Used by _kite_exc() to convert SDK exceptions at the adapter boundary.
_KITE_ERROR_MAP: dict[str, type[BrokerError]] = {
    "TokenException":    BrokerAuthError,
    "NetworkException":  BrokerNetworkError,
    "OrderException":    BrokerOrderError,
    "InputException":    BrokerInputError,
    "DataException":     BrokerNetworkError,
    "GeneralException":  BrokerError,
}




def _kite_exc(e: Exception) -> BrokerError:
    """Wrap a kiteconnect SDK exception in the typed BrokerError hierarchy."""
    cls = _KITE_ERROR_MAP.get(type(e).__name__, BrokerError)
    return cls(str(e), broker="zerodha_kite", code=type(e).__name__)


def to_kite_qty(exchange: str, raw_qty: int, lot_size: int) -> int:
    """Translate raw contract qty to Kite's quantity convention.

    NSE/BSE/NFO/BFO/CDS/BCD: quantity = contracts (no-op).
    MCX/NCO: quantity = LOTS — delegates to the shared exchange rule in
    _exchange_contracts_to_wire so the conversion logic lives in one place.

    Kept as a module-level function (not an instance method) because
    actions_preflight.py imports it directly.
    """
    return _exchange_contracts_to_wire(exchange, raw_qty, lot_size, label="KITE")


def from_kite_qty(exchange: str, kite_qty: int, lot_size: int) -> int:
    """Reverse of `to_kite_qty`: convert Kite's reported qty (whatever
    `place_order` was given) back to our internal contract qty.

    Sprint D fix — the chase loop reads `status.filled_quantity` from
    Kite and compares it against `remaining_qty` (which is contracts).
    For MCX/NCO Kite returns lots, so without this reverse-translate
    every MCX chase saw `filled_quantity=1` against `remaining=100`
    and triggered the partial-fill branch on every poll — corrupting
    `AlgoOrder.filled_quantity` (lots written into a contracts column)
    and starting an infinite chase even when the order had fully
    filled.

    Equity paths pass through unchanged (Kite already reports
    contracts on NSE/BSE/NFO).
    """
    if exchange in ("MCX", "NCO") and lot_size > 0 and kite_qty > 0:
        return kite_qty * lot_size
    return kite_qty


# Lot-size index — built lazily from the instruments cache, rebuilt
# when the cache refreshes. Pre-fix `get_lot_size` did an O(N) linear
# scan over ~90k instruments on every call; the ticket route +
# basket-margin path called it 2-3 times per order. Now O(1) dict
# lookup. Same `_TICK_INDEX` pattern in routes/orders.py.
_LOT_INDEX: dict[tuple[str, str], int] = {}
_LOT_INDEX_STAMP: object | None = None


def _rebuild_lot_index(items) -> None:
    """Merge (exchange, tradingsymbol) → lot_size entries from the
    instruments cache into _LOT_INDEX.  Never clears the dict so that
    stale entries survive partial-response or zero-lot_size returns.

    Entries with lot_size > 1 are always stored (real F&O lot sizes).

    D6 fix (2026-09) — a CONFIRMED lot_size == 1 (equity, or an NFO/
    BFO/CDS/BCD micro-lot contract) is now ALSO stored, except for
    MCX/NCO. Storing it distinguishes "genuinely confirmed lot_size=1"
    from "never looked up" (a true cache miss), which get_lot_size()
    now needs to return 0 (not 1) on for every exchange. MCX/NCO is
    excluded from this: `backend/api/routes/instruments.py`'s
    `_MCX_LOT_OVERRIDES` comment confirms Kite ships lot_size=1 for
    every MCX/NCO commodity NOT present in that override table, so an
    MCX/NCO "1" from the raw instruments dump is never a confirmed
    value — storing it would mask a genuine MCX cache-miss as "no
    translation needed" and silently skip the intended 503.

    Never downgrades an existing entry that's already > 1 — protects a
    valid, previously-cached F&O lot size from a bad partial response
    that happens to report 1 for the same key.

    Called once per cache version-stamp flip in get_lot_size()."""
    for inst in items:
        try:
            ls = int(inst.ls)
        except (TypeError, ValueError):
            continue
        key = (inst.e, inst.s)
        if ls > 1:
            _LOT_INDEX[key] = ls
        elif ls == 1 and str(inst.e).upper() not in ("MCX", "NCO"):
            existing = _LOT_INDEX.get(key)
            if existing is None or existing <= 1:
                _LOT_INDEX[key] = ls


async def ensure_lot_index() -> bool:
    """Bring `_LOT_INDEX` up to date with the instruments cache.

    Async, so callers that run in the event loop can warm the index before
    a synchronous worker (for example the orders list) reads it. Returns
    False when the instruments cache is unavailable.
    """
    global _LOT_INDEX_STAMP
    try:
        from backend.api.cache import get_or_fetch
        from backend.api.routes.instruments import _fetch_instruments, _TTL_SECONDS
        resp = await get_or_fetch("instruments", _fetch_instruments,
                                  ttl_seconds=_TTL_SECONDS)
        if resp is not _LOT_INDEX_STAMP or not _LOT_INDEX:
            _rebuild_lot_index(resp.items if resp else [])
            _LOT_INDEX_STAMP = resp
        return True
    except Exception as e:
        logger.warning(f"[KITE-QTY] lot index refresh failed: {e}")
        return False


async def get_lot_size(exchange: str, tradingsymbol: str) -> int:
    """Look up lot_size from the instruments cache via `_LOT_INDEX`
    (O(1) dict lookup; rebuilt only when the cache version stamp
    flips).

    D6 fix (2026-09) — return convention, now uniform across every
    exchange (previously non-MCX misses silently returned 1, which
    let a genuinely-unknown NFO/BFO/CDS lot_size sail through
    `to_kite_qty` as a false "no translation needed" no-op, risking a
    wrong-unit quantity reaching the exchange — exactly the failure
    mode MCX already guarded against):
      - Found in cache: returns the confirmed lot_size (may be 1 for
        equity / a genuinely single-unit F&O contract — see
        `_rebuild_lot_index`).
      - NOT found / cache cold: returns 0 (sentinel for "unknown") for
        EVERY exchange, not just MCX/NCO.

    Callers must handle 0 — to_kite_qty raises ValueError when
    lot_size == 0; a 0 return lets the route layer raise a clean 503
    before invoking to_kite_qty rather than guessing.

    KNOWN GAP (flagged, not fixed here): `instruments.py`'s
    `_EXCHANGES` tuple does not include BFO/NCO/BCD, so those symbols
    are never loaded into the instruments cache at all — a lookup for
    them always misses and now always returns 0 (was 1 pre-fix). This
    is a deliberate behavior change: an always-wrong silent 1 is
    replaced by an honest "unknown" that blocks the order. Widening
    `_EXCHANGES` to actually populate those exchanges is a separate,
    bigger decision (touches the shared instruments cache used by
    other routes) — out of scope here.
    """
    if not await ensure_lot_index():
        _stale = _LOT_INDEX.get((exchange, tradingsymbol))
        if _stale is not None:
            logger.warning(
                "[KITE-QTY] using stale lot_size=%s for %s/%s — cache unavailable",
                _stale, exchange, tradingsymbol,
            )
            return _stale
        return 0
    # Cache miss sentinel: 0 for every exchange (unknown → callers must refuse).
    return _LOT_INDEX.get((exchange, tradingsymbol), 0)


# Kite rejects orders with `tag` > 20 chars: "invalid tags - maximum
# allowed length is 20". Defensive truncation at the adapter layer so
# no caller (including a future one that forgets the limit) can bypass
# it. Operator may see a slightly clipped tag in their Kite order
# history, but the order goes through instead of being rejected.
_KITE_TAG_MAX = 20

def _validate_kite_order_prices(
    order_type: str,
    price: Any,
    trigger_price: Any,
) -> None:
    """Validate that price / trigger_price fields are populated for
    order types that require them.

    Raises BrokerOrderError with a descriptive message before the SDK
    call so callers receive a typed error rather than an opaque
    kiteconnect InputException.
    """
    if order_type in ("LIMIT", "LMT"):
        if not (float(price or 0) > 0):
            raise BrokerOrderError(
                "LIMIT order requires price > 0", broker="kite"
            )
    if order_type in ("SL", "SL-M", "STOP_LOSS"):
        if not (float(trigger_price or 0) > 0):
            raise BrokerOrderError(
                "SL order requires trigger_price > 0", broker="kite"
            )
    if order_type == "SL":
        # SL (not SL-M) also requires a limit price for the order leg.
        if not (float(price or 0) > 0):
            raise BrokerOrderError(
                "SL order requires price > 0", broker="kite"
            )


def _check_kite_qty_ceiling(
    exchange: str,
    qty: int,
    symbol: str,
    is_close: bool,
) -> None:
    """Last-line-of-defence absurd-qty ceiling for place_order.

    MCX/NCO qty is LOTS on Kite.  50 lots is an exceptional but
    plausible institutional close; more than that on a new open order
    is almost certainly a typo.

    NFO/CDS/BFO qty is CONTRACTS.  50 000 catches 5-digit numeric
    typos while allowing large index-option books.

    Close orders (intent="close") bypass both ceilings so a full
    position unwind of any size can go through.
    """
    if not is_close and exchange in ("MCX", "NCO") and qty > 50:
        logger.error(
            "[ADAPTER-QTY-CEILING] REFUSING %s %s: qty=%s (MCX/NCO lots) "
            "> 50-lot absurd-value ceiling.", exchange, symbol, qty,
        )
        raise ValueError(
            f"[ADAPTER-QTY-CEILING] {exchange} qty={qty} exceeds 50-lot "
            f"absurd-value ceiling for {symbol}. Refusing at adapter layer."
        )
    if not is_close and exchange in ("NFO", "CDS", "BFO") and qty > 50000:
        logger.error(
            "[ADAPTER-QTY-CEILING] REFUSING %s %s: qty=%s > 50000-contract "
            "absurd-value ceiling.", exchange, symbol, qty,
        )
        raise ValueError(
            f"[ADAPTER-QTY-CEILING] {exchange} qty={qty} exceeds 50000-"
            f"contract absurd-value ceiling for {symbol}. Refusing at adapter layer."
        )
    if is_close and qty > 50 and exchange in ("MCX", "NCO"):
        logger.info(
            "[ADAPTER-QTY-CEILING] close-intent bypass: %s %s qty=%s lots "
            "(ceiling skipped for position unwind).", exchange, symbol, qty,
        )


def _truncate_tag(kwargs: dict[str, Any]) -> None:
    """In-place truncation of a Kite-bound order kwargs dict's `tag`
    field. No-op when `tag` is absent or None."""
    tag = kwargs.get("tag")
    if tag is None:
        return
    s = str(tag)
    if len(s) > _KITE_TAG_MAX:
        kwargs["tag"] = s[:_KITE_TAG_MAX]
        logger.warning(
            f"[KITE-TAG] tag truncated from {len(s)} → {_KITE_TAG_MAX} chars: "
            f"{s!r} → {kwargs['tag']!r}"
        )


class KiteBroker(Broker):

    def __init__(self, conn: KiteConnection) -> None:
        super().__init__()
        self._conn = conn

    # ── Identity + escape hatch ───────────────────────────────────────

    @property
    def account(self) -> str:
        return self._conn.account

    @property
    def broker_id(self) -> str:
        return "zerodha_kite"

    @property
    def kite(self):
        """
        Underlying KiteConnect SDK handle. Re-validates the token on
        every access (via `get_kite_conn(test_conn=False)`), so cheap
        after the singleton is warmed. Prefer the typed methods below
        — this property is the escape hatch for operations that
        haven't been lifted into `Broker` yet.
        """
        return self._conn.get_kite_conn()

    # ── Account state ─────────────────────────────────────────────────

    def profile(self) -> dict:
        return self.kite.profile()

    @recoverable("kite.holdings", attempts=2, backoff_s=0.5,
                 retry_on=(NetworkException, DataException))
    def holdings(self) -> list[dict]:
        return self.kite.holdings()

    @recoverable("kite.positions", attempts=2, backoff_s=0.5,
                 retry_on=(NetworkException, DataException))
    def positions(self) -> dict:
        return self.kite.positions()

    @recoverable("kite.margins", attempts=2, backoff_s=0.5,
                 retry_on=(NetworkException, DataException))
    def margins(self, segment: str | None = None) -> dict:
        return self.kite.margins(segment) if segment else self.kite.margins()

    @recoverable("kite.orders", attempts=2, backoff_s=0.5,
                 retry_on=(NetworkException, DataException))
    def orders(self) -> list[dict]:
        return self.kite.orders()

    def order_status(self, order_id: str) -> dict:
        """Targeted single-order status via Kite's `order_history`
        endpoint — returns the order's full lifecycle (placed → open →
        complete / cancelled / rejected). Last entry is the current
        state. Used by the chase engine's 20-s status poll; replaces
        a full `orders()` round-trip with a single-order REST call.

        Kite returns an empty list when the order_id is unknown — we
        map that to an empty dict so callers see the same shape as
        the default `orders()` filter."""
        try:
            history = self.kite.order_history(str(order_id)) or []
        except Exception:
            return {}
        return history[-1] if history else {}

    def trades(self) -> list[dict]:
        return self.kite.trades()

    # ── Market data ───────────────────────────────────────────────────

    @recoverable("kite.ltp", attempts=2, backoff_s=0.5,
                 retry_on=(NetworkException, DataException))
    def ltp(self, symbols: list[str]) -> dict:
        _KITE_RATE_LIMITER.throttle("quote")
        return self.kite.ltp(symbols)

    @recoverable("kite.quote", attempts=2, backoff_s=0.5,
                 retry_on=(NetworkException, DataException))
    def quote(self, symbols: list[str]) -> dict:
        _KITE_RATE_LIMITER.throttle("quote")
        return self.kite.quote(symbols)

    @ssot_fetch(mode="coalesce", key=lambda self, exchange=None: f"{self.account}:{exchange or ''}")
    def instruments(self, exchange: str | None = None) -> list[dict]:
        return self.kite.instruments(exchange) if exchange else self.kite.instruments()

    def historical_data(
        self,
        instrument_token: int,
        from_date: Any,
        to_date: Any,
        interval: str = "day",
    ) -> list[dict]:
        _KITE_RATE_LIMITER.throttle("history")
        return self.kite.historical_data(instrument_token, from_date,
                                         to_date, interval)

    def holidays(self, exchange: str) -> set[str]:
        return self.kite.holidays(exchange)

    # ── Order entry ───────────────────────────────────────────────────

    def basket_order_margins(self, orders: list[dict]) -> list[dict]:
        # Wrap the raw kiteconnect SDK exception the same way place_order
        # does (2026-12 real-money audit fix). Without this, a genuine
        # network/token/rate-limit failure talking to Kite surfaces with
        # its raw SDK class name (e.g. "NetworkException") as conn_
        # service's `error_type`, which RemoteBroker's `_ERROR_TYPE_MAP`
        # doesn't recognise (that map expects already-typed `BrokerError`
        # subclass names) — so it would fall through to a generic,
        # untyped `BrokerError` instead of the specific `BrokerNetworkError`
        # / `BrokerAuthError` / `BrokerRateLimitError` the preflight
        # margin-gate classifier (actions_preflight.py) relies on to
        # recognise a transport/infra failure as INCONCLUSIVE rather than
        # a confirmed margin shortfall. See `_kite_exc`'s own docstring.
        try:
            return self.kite.basket_order_margins(orders)
        except Exception as e:
            raise _kite_exc(e) from e

    def place_order(self, *, intent: str | None = None, **kwargs: Any) -> str:
        _truncate_tag(kwargs)
        # M3 — LIMIT/SL price validation + absurd-qty ceiling before SDK call.
        # Both checks are pure logic extracted to module-level helpers to keep
        # this method's CC below D.
        _validate_kite_order_prices(
            str(kwargs.get("order_type") or "").upper(),
            kwargs.get("price"),
            kwargs.get("trigger_price"),
        )
        _check_kite_qty_ceiling(
            str(kwargs.get("exchange") or "").upper(),
            int(kwargs.get("quantity") or 0),
            str(kwargs.get("tradingsymbol") or ""),
            (intent or "").lower() == "close",
        )
        _KITE_RATE_LIMITER.throttle("orders")
        try:
            return self.kite.place_order(**kwargs)
        except Exception as e:
            raise _kite_exc(e) from e

    def modify_order(self, order_id: str, **kwargs: Any) -> str:
        _truncate_tag(kwargs)
        # KiteConnect.modify_order() only accepts variety/order_id/
        # parent_order_id/quantity/price/order_type/trigger_price/
        # validity/disclosed_quantity — no exchange param. Callers
        # (actions_live.py `_action_live_modify_order`) pass `exchange=`
        # universally across brokers because Groww's modify_order
        # genuinely needs it to resolve the correct segment (MCX/NFO vs
        # cash) — so accept-and-ignore here rather than forwarding
        # blindly, which raises "unexpected keyword argument 'exchange'"
        # against the real SDK (same bug class as cancel_order, fixed
        # 2026-10-01).
        sdk_kwargs = {
            k: kwargs[k]
            for k in (
                "variety",
                "parent_order_id",
                "quantity",
                "price",
                "order_type",
                "trigger_price",
                "validity",
                "disclosed_quantity",
            )
            if k in kwargs
        }
        return self.kite.modify_order(order_id=order_id, **sdk_kwargs)

    def cancel_order(self, order_id: str, **kwargs: Any) -> str:
        # KiteConnect.cancel_order() only accepts variety/order_id/
        # parent_order_id — unlike place/modify, Kite's cancel endpoint
        # has no exchange param. Callers (chase.py `_cancel_order`) pass
        # `exchange=` universally because Groww's cancel_order genuinely
        # needs it to resolve the correct segment (MCX/NFO vs cash) —
        # so accept-and-ignore here rather than forwarding blindly, which
        # raises "unexpected keyword argument 'exchange'" against the
        # real SDK (confirmed prod incident 2026-10-01, AlgoOrder #1119).
        sdk_kwargs = {
            k: kwargs[k] for k in ("variety", "parent_order_id") if k in kwargs
        }
        _KITE_RATE_LIMITER.throttle("orders")
        try:
            return self.kite.cancel_order(order_id=order_id, **sdk_kwargs)
        except Exception as e:
            raise _kite_exc(e) from e

    # ── GTT / trigger orders ──────────────────────────────────────────
    #
    # Kite GTT shape (from kiteconnect SDK):
    #   trigger_type : "single" | "two-leg"
    #   orders       : list of {transaction_type, quantity, price,
    #                            order_type, product, exchange,
    #                            tradingsymbol}
    #   trigger_values: list[float]; len==1 for single, len==2 for OCO
    # See: https://kite.trade/docs/connect/v3/gtt/

    # `place_gtt`/`modify_gtt` removed (Bracket/Template-GTT removal, T3.1,
    # 2026-11) — confirmed zero callers outside the deleted
    # `backend/api/algo/template_attach.py`. `cancel_gtt`/`get_gtts` below
    # are KEPT — `orders_gtt.py` is a standalone, Bracket-independent
    # "view/cancel any broker GTT" feature.

    def cancel_gtt(self, gtt_id: str, *, exchange: str | None = None) -> str:
        # Kite SDK method is `delete_gtt`, not cancel — wrap for ABC consistency.
        # `exchange` is accepted for parity with the ABC + Dhan + Groww
        # signatures (the OCO pair-watcher passes it). Kite uses trigger_id
        # alone to identify the GTT so we just ignore it.
        del exchange  # unused on Kite
        resp = self.kite.delete_gtt(trigger_id=int(gtt_id))
        return str(resp.get("trigger_id", gtt_id) if isinstance(resp, dict) else gtt_id)

    @recoverable("kite.get_gtts", attempts=2, backoff_s=0.5,
                 retry_on=(NetworkException, DataException))
    def get_gtts(self) -> list[dict]:
        return self.kite.get_gtts()

    # translate_qty and normalise_qty are inherited from Broker base —
    # @exchange_qty_convention in the base handles MCX/NCO lots conversion.
