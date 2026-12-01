"""Funds endpoint — returns margins / cash / available margin per account."""

from datetime import datetime
from zoneinfo import ZoneInfo

import msgspec
import pandas as pd
import polars as pl
from litestar import Controller, Request, get
from litestar.exceptions import HTTPException

from backend.api.auth_guard import is_admin_request
from backend.api.rbac import (
    resolve_role_from_connection, user_scope_for_connection, normalise_role,
)
from backend.api.cache import get_or_fetch, invalidate, peek
from backend.api.helpers.snapshot_gate import closed_hours_or_broker
from backend.api.routes.positions_helpers import _is_broker_outage
from backend.api.schemas import FundsResponse, FundsRow
from backend.brokers import broker_apis
from backend.shared.helpers.date_time_utils import timestamp_display
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import mask_account

logger = get_logger(__name__)

_TTL = 30
_IST = ZoneInfo("Asia/Kolkata")

_COL_MAP = {
    'avail opening_balance': 'cash',
    'avail cash':            'live_cash',       # current cash. NOT the same field as Kite's
                                                 # avail.live_balance (that includes collateral) —
                                                 # this reads avail.cash (direct funds) only.
    'net':                   'avail_margin',
    'util debits':           'used_margin',
    'util option_premium':   'option_premium',  # Kite's "options premium utilised" — despite its
                                                 # name, NOT long-only: confirmed live 2026-11-30
                                                 # this goes NEGATIVE on a net-short-options book
                                                 # (e.g. -15.1L on one account holding mostly short
                                                 # MCX/NFO options), so it behaves as a NET premium
                                                 # figure (long debits positive, short credits
                                                 # negative), not a pure "cash spent on long options"
                                                 # debit as earlier comments here described. Not
                                                 # confirmed against Zerodha's own field-level docs —
                                                 # inferred from this one empirical data point.
    'avail collateral':      'collateral',
}

_SUM_COLS = ['cash', 'live_cash', 'avail_margin', 'used_margin', 'option_premium', 'collateral']


def _stale_since_map(per_acct: list) -> dict[str, str]:
    """Build {account → 'HH:MM IST'} from LKG-substituted frames BEFORE
    concat (which drops DataFrame.attrs). Mirrors positions/holdings."""
    out: dict[str, str] = {}
    if not per_acct:
        return out
    for _df in per_acct:
        _ss = _df.attrs.get("stale_since")
        if not (_ss and not _df.empty and "account" in _df.columns):
            continue
        _acct = str(_df["account"].iloc[0])
        try:
            out[_acct] = datetime.fromtimestamp(float(_ss), tz=_IST).strftime("%H:%M IST")
        except Exception:
            pass
    return out


def _rename_broker_cols(df: pl.DataFrame) -> pl.DataFrame:
    """Rename broker column names to schema names per _COL_MAP."""
    rename = {k: v for k, v in _COL_MAP.items() if k in df.columns}
    return df.rename(rename)


def _append_total_row(df: pl.DataFrame, present: list[str]) -> pl.DataFrame:
    """Append TOTAL row after per-account rows.

    `present` is always a subset of `_SUM_COLS` — the funds-meaning
    columns that must preserve the missing-vs-zero distinction (see
    `_fetch`'s targeted-fillna comment). Per-account rows are passed
    through untouched (a genuinely-missing field stays a Polars null,
    not a coerced 0). Polars' `.sum()` already skips nulls by default
    (matches pandas `skipna=True` semantics), so a null on SOME accounts
    never poisons a TOTAL that has at least one real contributor — it's
    simply excluded, not treated as contributing 0. But `.sum()` over a
    column that is null on EVERY account returns 0.0, not null — that
    would fabricate a fake "confirmed zero" TOTAL row out of pure
    missing data (e.g. a single-account deployment on a broker that
    doesn't surface a field at all). Guard explicitly: TOTAL is null
    for a column unless at least one account has a real value. No
    trailing `.fill_nan(0).fill_null(0)` here: every selected column is
    funds-meaning, so there is nothing left that legitimately needs a
    0-default at this stage.
    """
    totals = df.select([
        pl.when(pl.col(c).is_not_null().any())
          .then(pl.col(c).sum())
          .otherwise(None)
          .alias(c)
        for c in present
    ]).with_columns(pl.lit('TOTAL').alias('account'))
    return pl.concat([df.select(['account', *present]), totals], how='diagonal')


def _add_derived_columns(df_all: pl.DataFrame) -> pl.DataFrame:
    """Compute derived columns after TOTAL aggregation so the TOTAL row
    also carries correct derived values.

      available_funds = avail_margin  (broker's "net" — free for new trades)
      available_cash  = cash − option_premium  (SOD cash net of locked
                        long-option premiums)

    Unlike their source columns (avail_margin/cash/option_premium, which
    may now be a genuine null per the missing-vs-zero convention — see
    `_fetch`), these two are plain `float` fields on `FundsRow` (no
    `| None`), so a null source is coalesced to 0 here via `.fill_null(0)`
    — a convenience/display rollup is not itself a raw broker-confirmed
    value, so it degrades gracefully instead of propagating a null into
    a non-nullable field.
    """
    def _col(name):
        return pl.col(name) if name in df_all.columns else pl.lit(0.0)

    return df_all.with_columns([
        _col('avail_margin').fill_null(0).alias('available_funds'),
        (_col('cash').fill_null(0) - _col('option_premium').fill_null(0)).alias('available_cash'),
    ])


def _stale_flag_map(df: pl.DataFrame) -> dict[str, bool]:
    """Read {account → True} for rows flagged account_stale (breaker OPEN)."""
    if 'account_stale' not in df.columns:
        return {}
    return {
        r['account']: bool(r['account_stale'])
        for r in df.select(['account', 'account_stale']).to_dicts()
        if r.get('account_stale')
    }


def _hydrate_row(
    r: dict, stale_map: dict[str, bool], stale_since: dict[str, str],
) -> dict:
    """Thread account_stale + account_stale_since onto a per-account row.
    TOTAL row never stale — leaves fields untouched."""
    acct = r.get('account', '')
    if acct == 'TOTAL':
        return r
    r['account_stale'] = stale_map.get(acct, False)
    if r['account_stale'] and acct in stale_since:
        r['account_stale_since'] = stale_since[acct]
    return r


def _fetch() -> FundsResponse:
    per_acct = broker_apis.fetch_margins()
    stale_since = _stale_since_map(per_acct)
    raw = pd.concat(per_acct, ignore_index=True)
    # broker_apis.fetch_margins swallows Kite HTTP errors internally and
    # returns empty per-account frames on outage. An empty concat result
    # means EVERY account's call failed — signal of an upstream outage,
    # not a real "no data" state. Raise with the marker text so the
    # route's _is_broker_outage detector flips us to a 503 + clear msg.
    if raw.empty:
        raise Exception("Broker (Kite) returned no margin data — upstream Bad Gateway / outage")

    # Missing-vs-zero convention (see CLAUDE.md "Alert evaluation and
    # latching"): a genuinely absent/unmapped funds field (Dhan/Groww
    # adapters return NaN for these via _dhan_num_or_none/_gf_or_none — see
    # backend/tests/broker/test_funds_missing_vs_zero.py) must survive
    # as a null all the way to the API response, not get silently
    # coerced to a broker-confirmed-looking 0. Exclude the
    # funds-meaning columns (_COL_MAP's broker-side keys — net,
    # avail cash, avail opening_balance, util debits, avail collateral,
    # util option_premium) from the blanket fillna; only fill OTHER
    # numeric columns (e.g. 'enabled', flattened sub-fields not in
    # _SUM_COLS) that don't carry alert/display meaning downstream.
    numeric_cols = raw.select_dtypes(include='number').columns
    fillable_cols = [c for c in numeric_cols if c not in _COL_MAP]
    if fillable_cols:
        raw[fillable_cols] = raw[fillable_cols].fillna(0)
    df = _rename_broker_cols(pl.from_pandas(raw))

    # Dtype-stability guard: pl.from_pandas can infer a Utf8/Object
    # dtype for a funds-meaning column whose only value across ALL
    # concatenated accounts is None (e.g. a single-account frame where
    # a Dhan/Groww adapter's _dhan_num_or_none/_gf_or_none returned
    # None for every row of that column — pandas keeps it as an
    # all-None `object` column instead of upcasting to float64, and
    # Polars in turn infers String rather than Float64). Cast the
    # funds-meaning columns to Float64 (null-preserving, strict=False)
    # so `_append_total_row`'s `.sum()` and `_add_derived_columns`'
    # arithmetic never encounter a non-numeric column — a numeric
    # string still round-trips correctly; only a genuine null stays null.
    _cast_cols = [c for c in _SUM_COLS if c in df.columns]
    if _cast_cols:
        df = df.with_columns([
            pl.col(c).cast(pl.Float64, strict=False) for c in _cast_cols
        ])

    present = [c for c in _SUM_COLS if c in df.columns]
    df_all = _add_derived_columns(_append_total_row(df, present))

    stale_map = _stale_flag_map(df)
    rows = [
        FundsRow(**_hydrate_row(r, stale_map, stale_since))
        for r in df_all.to_dicts()
    ]
    stale_accts = sorted(k for k, v in stale_map.items() if v)
    return FundsResponse(
        rows=rows,
        refreshed_at=timestamp_display(),
        stale_accounts=stale_accts,
    )


def _funds_scope_trader(resp: FundsResponse, allowed_set: set[str]) -> FundsResponse:
    """Narrow *resp* to a trader's allowed accounts.

    TOTAL row is always preserved in `rows` so the firm-wide rollup stays
    meaningful even after a scoped filter (matches holdings/positions
    trader-scope behavior). `stale_accounts` never contains "TOTAL" (see
    `_hydrate_row` — the TOTAL row is skipped from `account_stale`
    tagging, and `_stale_flag_map` only records real per-account codes),
    so a plain intersection against `allowed_set` is sufficient — same
    scoping treatment as rows/summary in positions_helpers._apply_trader_scope
    and holdings._scope_and_mask_holdings.
    """
    return msgspec.structs.replace(
        resp,
        rows=[r for r in resp.rows
              if str(getattr(r, "account", "")).upper() in allowed_set
              or str(getattr(r, "account", "")).upper() == "TOTAL"],
        stale_accounts=[a for a in resp.stale_accounts
                        if str(a).upper() in allowed_set],
    )


def _funds_mask_accounts(resp: FundsResponse) -> FundsResponse:
    """Mask account identifiers for non-admin callers — rows AND
    stale_accounts (copy-not-mutate so the shared cache doesn't end up
    holding masked codes — was the demo→signin lag bug).

    mask_account's UNREGISTERED fallback collides same-prefix accounts
    (e.g. DH6847/DH3747 both -> "DH####") — masking stale_accounts this
    way is intentionally conservative (a masked session may distrust a
    root it didn't strictly need to), matching the documented behavior
    in positions_helpers._apply_account_mask.
    """
    def _mask(row):
        if row.account == 'TOTAL':
            return row
        return msgspec.structs.replace(row, account=mask_account(row.account))
    return msgspec.structs.replace(
        resp,
        rows=[_mask(r) for r in resp.rows],
        stale_accounts=sorted({mask_account(a) for a in resp.stale_accounts}),
    )


async def order_margin_for(
    *, account: str, symbol: str, exchange: str, side: str, qty: int,
    product: str, order_type: str, price: float,
) -> dict:
    """Kite's required margin for one order, from a basket-margin dry run. Places nothing."""
    from backend.api.algo.actions_preflight import (
        _preflight_build_basket_orders, _preflight_fetch_basket_margin,
        _preflight_parse_basket_margin,
    )
    from asyncio import get_running_loop

    from backend.brokers import get_broker

    side_u = side.upper()
    exch = exchange.upper()
    if side_u not in ("BUY", "SELL") or qty <= 0 or not symbol:
        raise HTTPException(
            status_code=400,
            detail="side must be BUY or SELL, qty must be > 0, symbol is required",
        )
    broker = get_broker(account)
    orders = await _preflight_build_basket_orders(
        broker, exch, symbol, side_u, qty, order_type, product, "regular", price, None,
    )
    bm = await _preflight_fetch_basket_margin(broker, get_running_loop(), orders)
    if isinstance(bm, Exception):
        raise HTTPException(status_code=502, detail="Broker margin check unavailable")
    return {
        "account": account,
        "symbol": symbol,
        "exchange": exch,
        "side": side_u,
        "qty": qty,
        "product": product,
        "order_type": order_type,
        "required_margin": _preflight_parse_basket_margin(bm),
        "source": "kite_basket_margin",
    }


class FundsController(Controller):
    path = "/api/funds"

    @get("/order-margin")
    async def get_order_margin(
        self, account: str, symbol: str, exchange: str, side: str, qty: int,
        product: str = "MIS", order_type: str = "MARKET", price: float = 0.0,
    ) -> dict:
        return await order_margin_for(
            account=account, symbol=symbol, exchange=exchange, side=side, qty=qty,
            product=product, order_type=order_type, price=price,
        )

    @get("/")
    async def get_funds(
        self, request: Request, fresh: bool = False, skip_ltp: bool = False,
    ) -> FundsResponse:
        # ?skip_ltp=1 accepted as a no-op — funds have no LTP concept, but
        # the RefreshButton fans this parameter out to every book route
        # (positions/holdings/funds) during both-markets-closed clicks so
        # the API surface stays uniform. See RefreshButton.svelte.
        _ = skip_ltp  # accepted, ignored — funds already broker-authoritative
        try:
            # ?fresh=1 — operator-requested refresh bypasses all gates and
            # forces a live broker call regardless of market hours.
            if fresh:
                invalidate("funds")
                # Also drop the raw-DataFrame cache so the refetch below
                # sees fresh broker state (matches positions / holdings).
                try:
                    from backend.brokers.broker_apis import (
                        _raw_cache_invalidate, dhan_next_poll_clear,
                        _use_conn_service,
                    )
                    _raw_cache_invalidate("margins")
                    # Reset the Dhan interval gate so ?fresh=1 bypasses
                    # cold/warm cadence and always hits the broker.
                    # Under conn-service the _dhan_next_poll dict lives in
                    # conn_service's process — proxy the reset over UDS.
                    if _use_conn_service():
                        from backend.brokers.client.api import dhan_poll_reset_remote
                        await dhan_poll_reset_remote()
                    else:
                        dhan_next_poll_clear()
                except Exception:
                    pass
                resp = await get_or_fetch("funds", _fetch, ttl_seconds=_TTL)
            else:
                # Canonical snapshot gate. When market is closed, snapshot_fn
                # is called instead of broker_fn. snapshot_fn uses peek() —
                # the in-process TTL cache — because daily_book stores funds in
                # a nested Kite-shape payload (segment → available/utilised
                # sub-dicts) that requires re-running the full rename/aggregate
                # pipeline to reconstruct FundsResponse. Using the hot TTL
                # cache as the snapshot avoids re-implementing that pipeline
                # and is equivalent for the closed-hours use case.
                # fallback_to_snapshot_on_broker_error=True: if the broker
                # returns zero/empty margins off-market (post-settlement
                # clearing), the last known cache value is served instead.
                async def _funds_snapshot_fn() -> FundsResponse:
                    cached = peek("funds")
                    if cached is not None:
                        return cached
                    # Cache cold — funds has no DB snapshot source (unlike positions/holdings).
                    # Call broker directly: it's the only data source available.
                    return await get_or_fetch("funds", _fetch, ttl_seconds=_TTL)

                async def _funds_broker_fn() -> FundsResponse:
                    return await get_or_fetch("funds", _fetch, ttl_seconds=_TTL)

                resp, _source = await closed_hours_or_broker(
                    exchange="NSE",
                    snapshot_fn=_funds_snapshot_fn,
                    broker_fn=_funds_broker_fn,
                    fallback_to_snapshot_on_broker_error=True,
                    route_key="funds",
                )
            # Horizontal scoping (slice 5) — trader sees only their
            # assigned_accounts. Firm-wide roles untouched. TOTAL row
            # is always preserved so the page-level rollup remains
            # meaningful even after a scoped filter.
            role = normalise_role(resolve_role_from_connection(request))
            if role == "trader":
                allowed, _ = await user_scope_for_connection(request)
                allowed_set = {str(a).upper() for a in (allowed or [])}
                resp = _funds_scope_trader(resp, allowed_set)
            # Account-ID masking — admin/designated only see raw codes.
            if not is_admin_request(request):
                return _funds_mask_accounts(resp)
            return resp
        except Exception as e:
            logger.error(f"Funds API error: {e}")
            if _is_broker_outage(e):
                raise HTTPException(
                    status_code=503,
                    detail="Broker (Kite) is temporarily unavailable. Try again shortly.",
                )
            raise HTTPException(status_code=500, detail=str(e))
