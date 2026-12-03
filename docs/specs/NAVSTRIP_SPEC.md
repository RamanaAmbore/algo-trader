# NavStrip Specification

Single source of truth for the NavStrip header band behavior across all market states
and execution modes. The NavStrip is a fixed band pinned below the navbar showing live
P&L, margin, cash, and holdings aggregates across all broker accounts.

**Version**: 2.3.3 — 2026-12-02  
**Owner**: Platform  
**Linked files**: `frontend/src/lib/PositionStrip.svelte` · `frontend/src/lib/NavBreakdown.svelte` · `frontend/src/lib/BrokerHealthBadge.svelte` · `frontend/src/lib/InfoHint.svelte` · `frontend/src/lib/data/nav.js` · `backend/api/routes/positions.py` · `backend/api/routes/nav.py` · `backend/api/algo/nav.py` · `backend/api/algo/pnl_math.py`

---

## Contents

1. [Pill Layout and Slot Values](#1-pill-layout-and-slot-values)
2. [Data Sources and SSOT](#2-data-sources-and-ssot)
3. [Live-Tick Delta Correction](#3-live-tick-delta-correction)
4. [Snapshot Freeze and Reset](#4-snapshot-freeze-and-reset)
5. [Data Freshness and Staleness](#5-data-freshness-and-staleness)
6. [Color Coding](#6-color-coding)
7. [Edge Cases](#7-edge-cases)
8. [Test Coverage Map](#8-test-coverage-map)

---

## 1. Pill Layout and Slot Values

Three pills and one holdings pill cluster below the navbar, separated by gaps: P, M, H. (The
former standalone C pill was removed 2026-12; its Available Cash value is now the third value
of the M pill.) Each pill shows two to four values separated by slashes: P shows four, M shows
three, H shows three.

### Pill label click-to-breakdown

Clicking any P/M/H pill **label** (the letter identifier) opens a **NavBreakdown panel**
showing a per-account breakdown of that pill's aggregate value. The panel appears as a
fixed overlay below the NavStrip, anchored to the right edge, spanning `min(28rem, 100vw)`
in width. Content scrolls vertically if needed. Dismiss via Escape key or clicking outside
the panel. The panel coexists independently with any modal on the pill's **value slot**.

**NavBreakdown panel header** (commit 7ccb2e50): The breakdown panel now uses a 
`canonical-modal-header` bar with a slot-mapped title. Each breakdown panel displays:
- P → "Positions P&L"
- M → "Margin" (2026-12: gained a Cash column, mirroring the M pill's third value)
- H → "Holdings"

The close button lives inside the header (no longer floating position:absolute). 
Files: `frontend/src/lib/PositionStrip.svelte`, `frontend/src/lib/NavBreakdown.svelte`.

**NavBreakdown P-slot per-account day P&L source** (Sep 2026, commit 42b5573b):
Each account row in the P-pill breakdown now reads `positionsDayPnlStore.byAccount[acct.toUpperCase()]`
(live-LTP-aware via portfolioStore's `_posAgg` computation) instead of computing 
`baseDayPnlForPosition(p)` on raw broker rows. The `portfolioStore.positions.byAccount` map
accumulates `p._day_pnl` per account in the same pass as `byKey`, keyed uppercase with a 
`'TOTAL'` entry for the grand total. This ensures NavBreakdown P-slot per-account values 
match Pulse positions values exactly, eliminating stale `day_change_val` discrepancies.

**NavBreakdown P:1 TOTAL row SSOT** (Aug 2026, commit b33d056b): The TOTAL row in the 
P-pill breakdown reads `positionsDayPnlStore.total` directly (the canonical live day P&L 
aggregate), ensuring the TOTAL always matches the P:1 pill value in the NavStrip exactly. 
This remains consistent even when MarketPulse pulse-override is active via `setFromPulse`, 
eliminating any divergence between the breakdown TOTAL and the NavStrip header value.

### FIRM NAV card breakdown popups (PerformancePage, 2026-12)

Outside NavStrip, on the public `/performance` page, the FIRM NAV card
(`frontend/src/lib/NavCard.svelte`) makes its Day P&L, Realized and Unrealized values
clickable. Each opens `frontend/src/lib/NavCardBreakdown.svelte`.

- **Not a NavBreakdown instance.** It matches NavBreakdown's visual format but is a
  centred modal, because NavCard lives outside the algo layout that hosts NavBreakdown.
- **Per-account grid plus formula.** The popup shows each account's contribution and the
  components behind the number.
- **Reconciled to the card.** Rows always sum to the card total already on screen. Any
  residual folds into an "Unattributed" row, so the popup and card can never disagree.
- **Sources.** Realized comes from `net_account_totals` on the pnl-by-account-month response.
  Unrealized and today's-closed realized come from the per-account maps on
  `portfolioAggregates` (see §2).
- **Masking.** Server-side convention: admin sees real codes, everyone else sees masked
  codes. The popup adds no client-side masking.
- **Gated to authenticated users (2026-12-01).** An anonymous visitor still sees the FIRM
  NAV card's Day P&L / Realized / Unrealized figures (the card itself is intentionally public
  — see §2's SSOT table), but those values are not clickable and the popup never opens for
  them. `NavCard.svelte`'s own `isLoggedIn` signal gates both the markup (no `role="button"`,
  no `nav-clickable` class, no click/keydown handler) and `_openBreakdown()` itself refuses
  when logged out, defense in depth. The per-account drill-down is an operator-traceability
  tool, not a public disclosure surface.
- **Palette follows the mount, not a hardcoded theme (2026-12-01).** `NavCardBreakdown.svelte`
  is `use:portal`-ed to `document.body` to escape `.card-theme-cream`'s stacking context, which
  also breaks CSS-variable inheritance from that wrapper. So the popup takes an explicit
  `theme` prop (`'cream'` | `'dark'`), resolved by `NavCard.svelte` from its own DOM ancestor at
  click time (`.closest('.card-theme-dark')`). On the public `/performance` page this resolves
  to `'cream'`: the panel, header and ag-Grid (`ag-theme-ramboq`, the same cream grid theme
  PerformancePage's own grids use) render in the public cream palette instead of the dark
  navy/amber/cyan algo theme. A future dark-theme embed (e.g. `/dashboard`) would resolve
  `'dark'` and keep the original look — no such embed exists today (`NavCard` is only mounted
  from `PerformancePage.svelte`, which only mounts on `/performance`).

### P pill: Positions P&L

Formula: four slots displaying position profit from four perspectives.

| Slot | Value | Scope | Formula |
|---|---|---|---|
| 1 | Day Market P&L (actual) | All positions (NSE/BSE/NFO/MCX/CDS) | `positionsDerivedStore.total.day_pnl` (5s cadence) |
| 2 | Day Model P&L | F&O positions only | `portfolioAggregates.modelDayPnl` (see below) |
| 3 | Lifetime P&L | All positions (NSE/BSE/NFO/MCX/CDS) | `Σ p.pnl` + live-tick delta |
| 4 | F&O expiry profit | Derivatives only (NFO/MCX/CDS/BFO) | `positionsDerivedStore.total.exp_pnl` (5s cadence) |

**Slot 2 — Day Model P&L (added 2026-12; renamed 2026-12-02 from "Adjusted Market
Change"; relabelled 2026-12-03 from "Theoretical Day P&L" — same metric, clearer label).** A
portfolio-wide *model-derived* Day P&L move: every F&O leg is repriced with the frozen-vol
Black-Scholes/Black-76 model against this morning's baseline. It is distinct from slot 1, the
actual market Day Market P&L. The two values diverge by the theta and vega bleed that the market
mark does not show. It is rendered
in italic with a dashed underline (`.ps-model`) so it reads as a model estimate, and it is
sign-coloured (`ps-pos` / `ps-neg` / `ps-flat`) like the other P slots.
- **Also referenced from the breakdown popup (2026-12-02; per-account column 2026-12-03).**
  Clicking any P-pill value opens `NavBreakdown.svelte`'s P panel. Day Model P&L is its own grid
  column, summed per account from the per-row values, plus a total.

- **Backend source.** Per-row `PositionRow.model_day_pnl` (`backend/api/schemas.py`), stamped
  fresh on every request by `_enrich_model_day_pnl()` (`backend/api/routes/positions.py`) from
  durable `daily_book` data. The sibling per-unit `PositionRow.model_price` is stamped by the same
  pass. For a futures leg it equals `last_price`. `PositionsResponse.theoretical_daily_loss` is
  kept in the schema but is never populated by the positions route. It is no longer a
  `run_cycle`-published side-channel.
- **Frontend path.** The frontend sums each row's `modelDayPnlContribution()` via `sumModelDayPnl()`
  (both `frontend/src/lib/data/nav.js`), exposed as `portfolioAggregates.modelDayPnl` in
  `portfolioStore.svelte.js`. There is no separate cache or getter.
- **F&O-scoped actual-Day-P&L fallback (operator decision, 2026-12-03).** A row with no resolved
  `model_day_pnl` (e.g. an F&O leg opened or closed earlier today, where no
  `prev_settlement_pnl`/baseline exists yet) is no longer silently skipped. For an F&O leg only
  (`isFOSymbol`), `modelDayPnlContribution()` falls back to that SAME leg's own actual market Day
  P&L — the identical `baseDayPnlForPosition()` value P:1 already sums for this row — so P:2
  roughly reconciles with P:1 instead of silently under-reporting with no on-screen indicator. A
  row WITH a resolved model value still uses the model figure (legitimately different from the
  actual move by theta/vega bleed), so the two slots are not expected to match exactly even after
  this fix. A non-F&O (equity) row has no model concept at all and is NOT given this fallback — it
  still contributes nothing, preserving the pure-equity "renders `—`" behaviour below.
- **Null, never 0.** A row that makes no contribution at all (a non-F&O row with no resolved model
  value) is excluded. The aggregate returns `null` only when zero rows made a contribution (for
  example a pure-equity book). A flat `0` would falsely read as a confirmed flat model book.
- **NavBreakdown parity.** The P-pill breakdown popup's per-account/TOTAL "Day Model P&L" figures
  read each row through the identical `modelDayPnlContribution()` helper (not the raw
  `model_day_pnl` field), so the popup can never silently diverge from the pill's own
  `sumModelDayPnl()` total.

**New-position override** (slot 1 only): When `overnight_quantity = 0` AND `day_change_val = 0`
AND `pnl ≠ 0`, the broker omitted intraday decomposition. Fall back to lifetime `pnl` as the
safest approximation. Applied by `baseDayPnlForPosition()`.

#### Slot 1 Day P&L Breakup modal (REMOVED)

The `DayPnlBreakup` modal (previously opened by clicking the Day P&L value in slot 1,
showing a per-account/per-symbol intraday breakup table) was unmounted and deleted
(frontend dead-code pass, 2026-10) — no caller referenced it. Slot 1's value is no
longer clickable; it displays the aggregate only.

#### EXP Slot Specification (Slot 4)

The expiry profit (EXP) slot shows the profit/loss across all F&O positions if they expired 
(were settled) at the current spot price, right now. Equity positions are excluded from this 
slot (but included in the H pill).

**SSOT: `positionsDerivedStore.total.exp_pnl`** — module-level singleton in 
`frontend/src/lib/data/positionsDerivedStore.svelte.js`. The store computes expiry P&L 
on 5s book-poll cadence (synchronized with broker positions refresh) and immediately 
on postback fill events (cache invalidation → positionsStore refresh → store recomputes).

**Formula by leg state**:

1. **Open leg** (qty ≠ 0): `expiryPnl(leg, spot) + (leg.realised || 0)`
   - `expiryPnl` computes intrinsic profit at current spot
   - `leg.realised` is added for partial-close positions (contracts closed earlier in the 
     same position entry; e.g., sold 5 of 10 NIFTY CE contracts today)
   - Example: long 2 CE 2850, spot 2875, 1 contract closed for +30 today
     → `2 × (2875 − 2850) = +50` (intrinsic) + `30` (realised) = `+80` total

2. **Closed leg** (qty = 0): `leg.realised || leg.pnl`
   - When qty is 0, the entire position was exited during the session
   - Realized P&L is locked in `leg.pnl` (broker snapshot field)
   - No spot lookup needed — the value is certain, independent of current market price
   - Example: sold 2 CE 2850 short, covered today for +100 profit → contributes +100 total

**Spot resolution** (for open legs):
- `underlyingSpotStore.getUnderlyingSpot(root)` (SSOT, fetched via batchQuote) — most 
  accurate; used by both PositionStrip and the derivatives page so NavStrip and 
  derivatives Exp P&L always agree
- Falls back to 0 when root is not yet loaded in the store
- batchQuote is triggered every 5s (book-poller cadence) by PositionStrip's 
  `_loadUnderlyingSpots()`; live LTP ticks patch per-tick via 
  `patchUnderlyingSpot(root, ltp)`
- If no spot can be resolved, the leg contributes 0 (no error thrown)

**Cadence**: 5s book-poll + immediate on postback fill. Store recomputes when broker 
positions refresh; no 4Hz throttling applied (unlike legacy `_throttledTick` approach).

#### Exp P&L Spot Architecture (SSOT Consolidation)

The NavStrip Exp P&L slot and the `/admin/derivatives` page Exp P&L column previously
used different spot-price fallback chains, causing divergence. As of 2026-09, both
surfaces share a single SSOT: `underlyingSpotStore` in `frontend/src/lib/data/underlyingSpotStore.svelte.js`.

**Store design**:
- Module-level `$state({})` map: `{ ROOT: { ltp, day_pct, prev_close } }` 
  (e.g., `{ CRUDEOIL: { ltp: 5788, day_pct: 0.4, prev_close: 5763 } }`)
- Exported getter `getUnderlyingSpot(root)` → returns `.ltp` or 0
- Exported loader `loadUnderlyingSpots(pairs)` → fetches batchQuote, populates store, 
  publishes to symbolStore via `publishPulseQuotes` so OptionsPayoff charts stay fresh
- Per-tick patcher `patchUnderlyingSpot(root, ltp)` → updates LTP only, preserves 
  day_pct/prev_close from last batchQuote

**PositionStrip refresh cadence**:
- Calls `_loadUnderlyingSpots()` every 5s (book-poller cadence) to fetch fresh 
  underlying quotes via batchQuote for all F&O option positions
- Options-only; futures use their own tradingsymbol (already in symbolStore from 
  `_publishPositionsRows`), so no batchQuote needed for futures
- tickBus handlers call `patchUnderlyingSpot(root, ltp)` for per-tick LTP updates 
  between 5s polls
- Failures are silent (catch/ignore) so a batchQuote error doesn't block strip rendering

**Derivatives page equivalence**:
- `/admin/derivatives` page's `loadUnderlyingQuotes()` also delegates to 
  `loadUnderlyingSpots()`, writing to the same shared store
- Both pages read via `getUnderlyingSpot(root)` → converged Exp P&L values

**Real anchor contract for a HELD position (2026-12-02)** — `getUnderlyingSpot(root, anchorTs)` gained an
optional second argument: when a position is held for `root` and its row carries a resolved
`underlying_anchor_contract` (backend, MCX bimonthly roots only — GOLD/GOLDM/SILVER/SILVERM), the caller
passes that symbol and the LTP resolves against it instead of the plain front-month lookup — the SAME real
contract the Payoff chart's own marker uses, per `docs/specs/PULSE_SPEC.md` §17.1 (rewritten that same day).
Omitting `anchorTs` preserves the original front-month behavior exactly (every other root, and any
root with no held position, is unaffected).

#### Positions Derived Store (positionsDerivedStore)

**Purpose**: Unified computation and caching of derived position metrics (day P&L, 
expiry P&L, and day change percentage) across all surfaces (NavStrip, MarketPulse, 
Derivatives page). Separates computation logic from presentation surfaces, allowing 
independent metric updates.

**Module**: `frontend/src/lib/data/positionsDerivedStore.svelte.js` (Sep 2026)

**Data structure**:
```javascript
{
  total: {
    day_pnl: number,        // aggregate day P&L across all positions
    exp_pnl: number,        // aggregate expiry P&L across all F&O positions
    extrinsic: number,      // aggregate extrinsic value (time value of options)
  },
  byKey: {
    "RELIANCE": {
      day_pnl: 500,
      exp_pnl: 1200,
      extrinsic: 50,
      pnl: 2400,            // lifetime P&L for this symbol
      prev_mv: 8000,        // reference market value (prev_close × |qty|)
      chg_pct: 6.25         // day change percentage = (day_pnl / prev_mv) × 100
    },
    "NIFTY24SEP28C24000": {
      day_pnl: 0,
      exp_pnl: -450,
      extrinsic: 120,
      pnl: -450,
      prev_mv: 5000,
      chg_pct: 0
    },
    ...
  }
}
```

**Cadence**: 4 Hz (symbolTickCount + 250ms throttle) — shared throttle cadence with 
legacy `positionsDayPnlStore`. Recomputes on broker positions refresh (5s poll) and 
immediate recompute on postback fill events (WebSocket order fills trigger cache 
invalidation → positionsStore refresh → store recomputes).

**Data flow**:
1. Broker positions arrive via 5s poll or postback fill
2. `positionsStore` updates (via `loadPositions()` or `order_update` handler)
3. Store's internal `$derived.by()` watches `positionsStore.value` and recomputes 
   all metrics: `day_pnl`, `exp_pnl`, `pnl`, `prev_mv`, and `chg_pct`
4. Updated values flow to NavStrip, Pulse grids, Derivatives page automatically via 
   `$derived` consumers

**Per-symbol `prev_mv` (previous market value)** — SSOT for day change percentage:
- `prev_close` (prior session settlement) or `average_price` (if prev_close ≤ 0)
- Multiplied by absolute quantity: `refPx × |qty|`
- Used as the denominator in `dayChangePct()` to prevent division-by-zero errors

**Per-symbol `chg_pct` (day change percentage)** — computed once per symbol at 4 Hz:
- Formula: `dayChangePct(day_pnl, prev_mv)` — returns `(day_pnl / prev_mv) × 100` or `null`
- Returns `null` when `prev_mv ≤ 0` (no valid reference market value)
- Callers use `?? 0` when a numeric fallback is required
- All surfaces (derivatives legs, MarketPulse positions, pulseColumns) read 
  `byKey[sym].chg_pct` directly — no surface re-computes it

**Helper: `dayChangePct(dayPnl, prevMv)`** — exported from `frontend/src/lib/data/nav.js`
- Pure function, no side effects
- Params: `dayPnl` (number or null), `prevMv` (previous market value, number or null)
- Returns: percentage (number) or `null`
- Guard: returns `null` if `dayPnl` is non-finite or `prevMv ≤ 0`
- Used by `positionsDerivedStore._computeDerived()` and aggregate TOTAL rows 
  in PerformancePage + MarketPulse

**Consumers**:
- **PositionStrip P:1 slot** — reads `store.total.day_pnl` for hero day P&L badge
- **PositionStrip P:4 slot** (expiry; was P:3 before the 2026-12 Adjusted Market Change slot) — reads `store.total.exp_pnl` for hero expiry P&L badge
- **MarketPulse Positions grid** — per-row cells read `store.byKey[sym].day_pnl`, 
  `store.byKey[sym].exp_pnl`, and `store.byKey[sym].chg_pct` for accurate display
- **Derivatives page overlay** — reads `store.byKey[sym]` for per-leg candidate day P&L, 
  exp P&L, and chg_pct
- **Aggregate TOTAL rows** — compute total `chg_pct` from summed `day_pnl` and `prev_mv` 
  via `dayChangePct()` helper

### M pill: Margin

Formula: available margin deployed / total margin capacity.

| Slot | Value |
|---|---|
| 1 | Available: `Σ funds.avail_margin` (deployable now) |
| 2 | Total: `Σ funds.used_margin + funds.avail_margin` (full capacity) |
| 3 | Cash: `portfolioAggregates.liveCashTotal` = `Σ funds.live_cash` (live deployable cash, buying power) |

Slot 3 (Cash) was the standalone C pill's slot 1 until the 2026-12 restructure. The C pill
itself was removed, and its "Total" slot (`longOptionsCashPaid` added on top of live cash) is
no longer shown in NavStrip. The C-slot values are still used by the dashboard's separate
Capital tab, which is outside NavStrip's scope.

Slot 3 colour: `.ps-cash` (bright sky `#7dd3fc`), signalling "cash" inside the violet pill.
It sign-flips to `ps-neg` when negative, matching the other M slots.

### H pill: Holdings

Formula: three slots displaying holding value and profit from three perspectives.

| Slot | Value | Formula |
|---|---|---|
| 1 | Today's MTM move | `Σ holdings.day_change_val + live-tick delta`; recomputed live via `(ltp − close) × qty` when available |
| 2 | Current value | Three-tier fallback (commit adc5e1f0): (1) `symbolStore ltp × qty` (SSE tick, most accurate), (2) `h.last_price × qty` (broker's last seen price, avoids invented value when last_price=0), (3) `h.cur_val` (broker computed value) |
| 3 | Lifetime P&L | `Σ holdings.pnl + live-tick delta` |

#### H:1 Holdings Today MTM — Live Recomputation

When a holding's live LTP is available (either from SSE tick via `symbolStore` or from 
`h.last_price` fallback), slot 1 recomputes the day MTM using the formula:

```
if (ltp > 0 AND close > 0 AND qty ≠ 0 AND |ltp − close| > 0.005):
  day_change = (ltp − close) × qty
else:
  day_change = broker_snapshot day_change_val
```

**Primary price reference** (`close`): `previous_close` from `daily_book` (frozen prior-session 
settlement UPSERT). Frozen on first intraday snapshot and never overwritten.

**Post-settlement guard** (Aug 2026): After NSE settlement (16:15 IST), Kite resets 
`previous_close ≈ ltp`. The delta threshold `|ltp − close| > 0.005` (> 0.5 paise) prevents 
computing spurious day P&L when prices converge at settlement. When the condition is false 
(including the settlement case where delta ≤ 0.005 paise), fallback to broker snapshot 
`day_change_val` — avoiding zero-values that result from `(settlement_price − settlement_price) × qty`.

**LTP sources** (in priority order):
1. Live SSE tick from `symbolStore.getSnapshot(sym).ltp` (for subscribed equities in the ticker)
2. Fallback to `h.last_price` from holdings snapshot (for equity holdings not on watchlist)
3. When neither is available, use broker snapshot `day_change_val` directly

**Post-settlement guard**: After market close, Kite resets `last_price = close_price = 
settlement_price`. The `|ltp − close| ≤ 0.005` gate detects this reset (price change < 0.5 paise) 
and skips the formula, falling back to snapshot `day_change_val` to avoid spurious zero-deltas 
during the stale-close window (15:30–next open for NSE; 23:30–next open for MCX).

**realisedToday fallback fix** (Aug 2026): When `pollLtp` is zero (no live LTP available), 
the fallback now uses `brokerDcv` (broker `day_change_val`) instead of hardcoded `0`. This 
ensures closed-hours grids display the correct day P&L snapshot instead of zeroing the value 
when SSE subscription is stale.

**Backend snapshot consistency** (closed-hours path): `backend/api/routes/holdings.py:_build_holding_row_from_snapshot` 
mirrors the frontend formula and uses `previous_close` as the primary reference when reconstructing 
`day_change_val` from snapshot. This ensures day P&L is identical whether the holding is read during 
market open (live recomputation) or after close (snapshot path).

**SSOT for holdings day P&L**: Module-level `holdingsDayPnlStore.svelte.js` (Aug 2026) exports 
`{ total, byKey }` — canonical source for all holdings day P&L values (nav strip, grids, dashboard). 
Updated on 5s book-poll cadence (live) or 30min closed-hours interval. Per-row grid Day P&L column 
reads from `store.byKey[symbol]` instead of computing independently, ensuring all surfaces show 
identical values.

**Holdings day P&L closePx guard** (Aug 2026, commit adc5e1f0): Guard is now 
`closePx <= 0` only. When `closePx > 0`, the store always computes `(liveLtp − closePx) 
× heldQty`. The earlier `closePx === avgCost` guard was removed — it incorrectly fell back 
to broker's `day_change_val` even on valid trading days when market price coincidentally 
equaled cost basis. Now only missing/zero `closePx` triggers fallback to snapshot 
`day_change_val`. Fallback chain for `closePx`: `previous_close` (from `daily_book`, 
frozen settlement) → `close_price` (from broker, may be stale overnight) → `ohlc.close` 
(from broker quote) → `0` (missing). Ensures day P&L remains stable during closed hours.

**setFromPulse paisa-level gate** (Aug 2026): MarketPulse notifies holdings store 
only when the aggregated day P&L total changes by ₹1 or more (paisa-level precision 
gate via `_lastPulseTotal`). Prevents jitter from rounding when store refreshes per-row 
values in rapid succession.

#### H:2 Holdings Current Value — Three-Tier Fallback

The current holding value (slot 2) uses a three-tier fallback chain to prevent the 
"invented value" bug where `cur_val = average_price × qty` (investment cost, not market 
value) appears as current value:

**Tier 1** (primary): `symbolStore.getSnapshot(sym).ltp × qty`  
Live SSE tick price, most accurate. Used when available.

**Tier 2** (fallback): `h.last_price × qty`  
Broker's last seen price from the holdings snapshot. Prevents the invented-value trap: 
when Dhan/Groww send `last_price = 0` (missing), the backend sets `cur_val = inv_val = 
average_price × qty`. Tier 2 computes `0 × qty = 0` (clearly missing), which is 
preferable to displaying the invented cost-basis value. Only used when `last_price > 0`.

**Tier 3** (final fallback): `h.cur_val`  
Broker's computed value from snapshot. Used when both Tier 1 and Tier 2 are unavailable 
(cold-cache, missing symbol, or zero last_price).

Added in commit adc5e1f0. Code path: `frontend/src/lib/PositionStrip.svelte` 
`_liveHoldingsValue`.

---

## 2. Data Sources and SSOT

Every value must match a canonical source to stay in sync with other surfaces.

| Slot | SSOT Surface | Implementation |
|---|---|---|
| P:1 | `positionsDerivedStore.total.day_pnl` (module-level singleton) | 5s book-poll cadence + immediate on postback fill. Store exports `{ total, byKey }` unifying day P&L and exp P&L computation. Consumed by PositionStrip P pill, MarketPulse grid cells, dashboard hero. |
| P:2 | `portfolioAggregates.modelDayPnl` (Day Model P&L) | Per-row `PositionRow.model_day_pnl` stamped by `_enrich_model_day_pnl()` (`routes/positions.py`) on every request from `daily_book`; summed via `modelDayPnlContribution()`/`sumModelDayPnl()` (`nav.js`) — an F&O row with no resolved `model_day_pnl` falls back to its own actual Day P&L (`baseDayPnlForPosition()`), 2026-12-03. `null` when no row makes a contribution, never 0. |
| P:3 | MarketPulse Positions grid TOTAL row, P&L column | `Σ p.pnl` summed + live delta |
| P:4 | `positionsDerivedStore.total.exp_pnl` (module-level singleton) | 5s book-poll cadence + immediate on postback fill. Same store as P:1 day_pnl but expiry-focused. Closed legs use `realised || pnl`, open legs use `expiryPnl(spot) + realised`. Spot sourced from `underlyingSpotStore`. |
| M:1, M:2 | `/api/funds` response margin fields | `funds[].avail_margin`, `funds[].used_margin` |
| M:3 | Broker's live cash (CA) via `portfolioAggregates.liveCashTotal` | `fundsStore.load()` → `funds[].live_cash` |
| H:1 | `portfolioStore.holdings` (unified SSOT via `portfolioStore.svelte.js`) | Canonical source: computes holdings day P&L via `baseDayPnlForPosition()` using `(ltp − previous_close) × qty`. `previous_close` frozen from `daily_book.ltp` (prior-session settlement LTP, not stale Kite BHAV). Updated on 5s broker refresh + immediate on data invalidation. Consumed via thin shim `holdingsDayPnlStore` (backward-compat wrapper) which delegates `.total` and `.byKey[symbol]` directly to store fields. |
| H:2 | MarketPulse Holdings grid TOTAL row, Value column | `pulseHoldingsStore` (shared with MarketPulse); three-tier fallback (commit adc5e1f0): (1) `symbolStore ltp × qty` (live SSE tick), (2) `h.last_price × qty` (broker's last seen price, prevents invented value when last_price=0), (3) `h.cur_val` (broker computed value) |
| H:3 | MarketPulse Holdings grid TOTAL row, P&L column | `_liveHoldingsTotal` ($derived); `(ltp − avg_cost) × qty` from symbolStore, fallback to `h.pnl` |

### Shared portfolio getters: Unrealized and today's-closed realized (2026-12)

`portfolioAggregates` in `frontend/src/lib/data/portfolioStore.svelte.js` exposes two live
getters, moved out of PerformancePage's own page-local computation so every surface reading
them agrees by construction.

- **`portfolioAggregates.unrealizedTotal`** = positions' unrealised leg (via
  `positionUnrealizedOnly()` in `nav.js`) + `portfolioAggregates.liveHoldingsTotal`. The
  holdings term is the same live-LTP-aware figure the H pill already uses. It is not a second
  independent re-sum of raw holdings P&L.
- **`portfolioAggregates.todaysClosedRealized`**: today's closed-position realised P&L. It was
  previously computed page-locally on PerformancePage.
- **Per-account maps** feeding the NavCard popups: `positionsUnrealizedByAccount`,
  `liveHoldingsTotalByAccount`, `todaysClosedRealizedByAccount`. The firm-wide scalars above
  are rewired to sum FROM these maps, so a popup row and the card total cannot drift apart.
- **Degradation.** Each leg freezes independently on a degraded or missing fetch. The combined
  `unrealizedTotal` is `null`, never a silent partial sum, while either leg has never loaded
  even once.

### NAV aggregate — per-account formula

The firm NAV is the sum of each account's own `nav`. Each account uses the formula its broker
identity supports, so the firm figure is never driven by one formula for every account.

**SSOT**: `compute_firm_nav()` in [nav.py](backend/api/algo/nav.py). `GET /api/nav/by-account`
([routes/nav.py](backend/api/routes/nav.py)) returns its `by_account` breakdown directly. The
frontend does not recompute NAV.

**2026-12-03 Kite real-cash NAV fix — CURRENT formula** (supersedes the 2026-11-30 "covered/
uncovered" branch for which formula a Kite account uses; full defect writeup, live before/after
numbers, and the open futures-settlement question are in `nav.py`'s own module docstring and the
dated CLAUDE.md "Critical math guards" entry). Two confirmed, live defects in the 2026-11-30 "v5"
formula for a Kite account: (A) it substituted real cash for the Console-synced
`cumulative_realized_pnl` figure — not the same number, and that figure can go stale for days;
(B) Kite always reports `realised = 0`, so a same-day-closed position's P&L (parked in
`unrealised`) contributed nothing, because v5 gated `unrealised` on `quantity != 0`.

| Account class | Today | `nav` formula | `nav_formula` |
|---|---|---|---|
| Kite (`_resolve_broker_kind_for_account` == `"kite"`) | ZG0790, ZJ6294 | `holdings_mtm + kite_positions_mtm + kite_cash` | `v5` |
| Non-Kite | Dhan, Groww | `cash_sod + option_premium + unrealised + realised + holdings_mtm` (v4, UNCHANGED, byte-identical) | `v4_fallback` |

**Components (Kite formula)**:
- `kite_cash` = `opening_balance − option_premium` (`_funds_kite_cash_from_df()`) — the
  SIGN-FLIPPED sibling of the informational `cash` field (`opening_balance + option_premium`).
  Confirmed live 2026-12-03: `util option_premium` equals MINUS today's net option premium cash
  flow exactly, so subtracting it restores the real premium receipt/payment into this morning's
  SOD cash.
- `kite_positions_mtm` (`_positions_kite_mtm_from_df()`), per row, classified via the existing
  `parse_tradingsymbol()`:
  - option (any quantity, including a same-day-closed `quantity == 0` row): `quantity × last_price`
    — the open market value. A closed row correctly contributes 0 — its exit premium is already
    in `kite_cash`; adding the row's `pnl` too would double-count it.
  - everything else (futures, or anything the parser can't classify): `_kite_nonoption_term()`.
    `overnight_quantity == 0` (opened this session) uses `pnl` (since-entry, no carry risk).
    `overnight_quantity != 0` (carried from a prior session) uses TODAY-ONLY M2M — the row's
    raw `m2m` field (live-fetch path) or `day_change_val` (closed-hours snapshot path), falling
    through to `pnl` only when neither is available. **Flagged UNVERIFIED (2026-12-04)**: the
    carried-leg branch assumes NSE/MCX's daily futures-MTM cash settlement DOES separately move
    `opening_balance` for a carried position's prior-day move — not resolved either way by
    2026-12-03's live data (both Kite accounts' only two futures rows were opened same-session,
    where `pnl == m2m == day_change_val`). See CLAUDE.md's dated entry for the diagnostic — it
    must compare `(opening_balance − option_premium)` day-over-day, NOT `opening_balance` alone,
    and reads per-account against a 3-way outcome table (confirms both assumptions / confirms the
    cash model but not futures settlement / the cash model itself is wrong).
- `holdings_mtm`: unchanged — Σ `cur_val` (qty × LTP) across holdings.
- `cumulative_realized_pnl`/`cash_flows_net`: now PURELY INFORMATIONAL for every account (Kite
  included) — never load-bearing for `nav`.
- `nav_cash`/`nav_positions` (additive, 2026-12-04): the EXACT two terms a row's own `nav` was
  built from — `kite_cash`/`kite_positions_mtm` for a Kite row, `cash`/`positions_mtm_v4` for a
  non-Kite row. `nav == nav_cash + nav_positions + holdings_mtm` is a UNIVERSAL identity across
  both branches, exposed on `NavByAccountRow` ([routes/nav.py](backend/api/routes/nav.py)) so a
  breakdown popup can reconcile without branching on `nav_formula`.

**Before/after, computed on the raw margins + positions rows captured by a live prod probe on
2026-12-03 (before this fix was written — not yet independently re-observed post-deploy)**:
ZG0790 ₹1,11,19,348.68 → ₹1,17,68,560.85 (+₹6,49,212); ZJ6294 ₹87,01,762.51 → ₹89,93,469.50
(+₹2,91,707). Unaffected by the 2026-12-04 futures refinement above (both accounts' futures rows
were opened same-session that day).

**Rules**:
- Firm `nav` = Σ of each account's own `nav`.
- `nav_formula` (`"v5"` or `"v4_fallback"`) is returned per account — the STRING is unchanged
  from the 2026-11-30 fix (so no consumer branching on it needs to change); only `"v5"`'s MEANING
  changed. It is now selected by broker identity, never by `broker_pnl_history` coverage.
- `understated` is set only by a genuine data problem: two accounts colliding under account
  masking, or a fetch failure. Lacking P&L history sync is never flagged — it no longer
  determines which formula an account uses at all.
- `pos_m2m`/`cash` in `by_account` stay fixed informational aggregates regardless of branch — they
  do NOT sum to `nav` for a Kite row. Use `nav_cash`/`nav_positions` for reconciliation instead.
- Collateral has no effect on NAV. Pledged shares are already counted in `holdings_mtm`.
- Selling or buying an option moves `kite_cash` and `kite_positions_mtm` by equal and opposite
  amounts at the moment of entry, so `nav` itself does not move — the operator's NAV-neutral-
  premium principle, now enforced structurally rather than via an additive cancellation term.
  **Unverified model, not independently confirmed:** `util option_premium` is MODELLED here as
  reflecting ONLY the day's own flow (resetting to 0 the day after a trade when no new trade
  happens), with `opening_balance` catching up by the settled amount — consistent with the real
  recorded `nav_daily` swing on 2026-11-20→21 (cash_total 10.40L→30.97L, nav +20.6L, holdings/
  positions unchanged — exactly 2× that day's premium), and internally self-consistent per
  `TestDayBoundaryContinuity`, but neither is direct proof of Kite's real day-to-day behaviour.
  This is why the OLD additive (`opening_balance + option_premium`) figure is informational-only
  for a Kite row and never summed into `nav` regardless — see the Kite real-cash NAV fix entry's
  Dec-4 diagnostic for how to verify the model directly.
- Consumer propagation confirmed: `auth.py` (`/api/auth/firm-nav`, NavCard), `investor.py` (LP
  portal unit pricing) and `background.py` (`nav_daily` writer) all read `compute_firm_nav()["nav"]`
  directly, with no parallel re-derivation.

**Known limitations (as of 2026-12-04)**:
- The futures-settlement question above is open — flagged, not resolved.
- `kite_cash` does not capture every intraday cash flow: a same-day holdings sale, a same-day
  equity buy, or `avail intraday_payin` are all currently invisible to the Kite formula (the same
  gap the old formula had — not introduced by this fix, not yet fixed).
- `_resolve_broker_kind_for_account()` defaults to `"kite"` on a resolution failure (cold
  registry) — indistinguishable from a real Kite id. See CLAUDE.md's dated entry for the cheaper
  fix identified (read `broker_id` from the existing `broker_accounts` DB query) but not yet
  implemented.
- `_fetch_margins_local()` (`backend/brokers/broker_apis.py`) fetches `segment="equity"` only.
  The live probe data is consistent with a unified cross-segment funds view (ZG0790's
  `util option_premium` equals the sum of its two MCX option rows' `sell_value` exactly), ruling
  out an untracked-NFO-position explanation — not independently confirmed against Zerodha's own
  docs; flag for the broker-layer owner to confirm, not a blocking question for this fix.
- **Two frontend surfaces display a now-broken Cash + Pos M2M + Holdings Value breakdown of
  `nav` for a Kite row** — `PerformancePage.svelte`'s NAV grid and its sole column factory
  `pulseColumns.js:mkNavBreakdownCols()`. Needs a frontend-agent follow-up: switch to the new
  `nav_cash`/`nav_positions` fields. Not fixed here (frontend is out of this agent's domain).
- `write_nav_snapshot()` persists `nav_daily.cash_total`/`positions_mtm` as the firm-wide
  informational aggregates, which no longer reconcile to `nav` for a Kite-heavy firm. Changing the
  persisted columns needs a migration — an operator decision, not implemented here.
- `nav_daily` rows from 2026-11-30 through this fix's deploy date carry the understated pre-fix
  value; the deploy-day step is the formula change, not performance. Any investor subscription/
  redemption priced in that window may need restating — an operator decision.
- Realised P&L (the now-informational `cumulative_realized_pnl` figure) is gross of brokerage
  and charges, not net.
- 2026-04-01 is the intentional baseline for all realized-P&L tracking (operator instruction,
  reaffirmed 2026-11-30 — matches `_BACKFILL_START` in `scripts/kite_console_pnl_sync.py` and
  `_DEFAULT_BACKFILL_START` in `scripts/dhan_pnl_sync.py`).
- Real deposits and withdrawals do not move NAV. `cash_flows_net` is hard-wired to 0.0 until a
  ledger source exists.
- Dhan/Groww's `option_premium` field has no confirmed source/semantics (see
  `_funds_null_cash_accounts`'s own docstring) — the Kite-only sign-flip and market-value
  treatment is deliberately NOT extended to them.

**Invariant**: a Kite account's `nav` never substitutes a Console-synced historical figure for
real cash, and a same-day-closed Kite row (option or future) is never silently dropped from
`nav`. A non-Kite account's `nav` stays byte-identical to the pre-2026-12-03 v4 formula.

---

## 3. Live-Tick Delta Correction

During market open, SSE ticks update position and holdings LTPs in real-time. The strip
adds a live-delta correction on top of the last broker poll value.

### Delta formula

For each row in positions/holdings:

```
live_delta = (live_ltp − poll_ltp) × quantity
```

where `live_ltp` is the current SSE snapshot and `poll_ltp` is the LTP from the last broker
poll. Aggregated by kind (P or H) and row identity (symbol + account) to avoid double-counting
when the same symbol appears in both positions and holdings.

### Market-open gating

Deltas are applied only when the relevant market is open:
- MCX rows during MCX hours (09:00–23:30 IST)
- NSE/BSE/NFO/BFO/CDS rows during NSE hours (09:15–15:30 IST)

Outside these windows, day-delta slots (P:1, H:1) show only the broker-poll value (no live
correction).

### SSE tick source validation

Live LTPs are sourced from `symbolStore` snapshots via `getSnapshot(sym)`. Only snapshots
with `ltp_ts > 0` (genuine SSE ticks, not REST-sourced quotes) contribute to the delta.
REST publishers (`publishPulseQuotes`, `_publishPositionsRows`) use `ltp_ts = 0` — when they
race with real SSE ticks, the timestamp gate prevents oscillation between two stale values.

---

## 4. Snapshot Freeze and Reset

The NavStrip distinguishes two classes of metrics:

**Lifetime metrics** (P:3, P:4, H:2, H:3): Always live, never frozen. Render directly from
live derived values. Reset does not apply.

**Day-delta metrics** (P:1, H:1): Freeze at market close; reset to 0 at next market open.
Frozen values persist all evening and weekend so the operator sees their end-of-session
P&L continuously.

### 08:00 IST Transition: Settlement Price Alignment

At 08:00 IST session open, `fix_daily_book_prev_close()` (called from `backend/api/background.py:_task_fix_daily_book`)
updates today's `daily_book` rows with settlement prices to ensure day P&L displays correctly. The function 
maintains a critical invariant: **both `ltp` and `prev_close` are set to the identical settlement close price 
at the same moment.**

**Primary path** (when broker settlement data available): Sets both `ltp` and `prev_close` to `close_price` in one UPDATE.

**Fallback path** (when settlement fetch unavailable, fixed commit 8b7dca73): Previously only updated `prev_close`, 
leaving `ltp` stale — causing a small LTP/P.Close mismatch right after 08:00. Now corrected to also set `ltp` 
in new-session mode via conditional `ltp_set_clause` (backend/api/algo/daily_snapshot.py:1227), so both columns 
are updated together in both paths.

This ensures day P&L = `(ltp − prev_close) × qty` computes correctly when both values reference the same 
settlement moment, avoiding the "price divergence bug" that produced ~0.5–2 bps visible mismatch during the 
first few minutes after 08:00 IST.

### Freeze sequence at market close

On `<exch>:close` event (NSE 15:30, MCX 23:30 IST):

1. Snapshot current poll-cycle values to `daily_book` table (idempotent UPSERT on
   `(date, account, kind, symbol)`)
2. Strip stops polling (30s interval pauses outside market hours)
3. Day-delta slots display the final poll value; live-tick delta no longer applies

### Reset sequence at market open

On `<exch>:open` event (NSE 09:15, MCX 09:00 IST, after Tier 1 cache clear):

1. Zero dispPositionsToday and dispHoldingsToday immediately
2. Delete localStorage cache key `strip.frozen`
3. Call `_load()` to fetch fresh positions/holdings/funds
4. Suppress day-delta display until the first fresh poll completes (guard via
   `_openTransitionStamp` snapshot + `_pollCycleStamp > _openTransitionStamp` check)
5. After first poll: day-delta slots track live derived values from the new session

### Execution-mode transitions

Mid-session SIM↔LIVE mode switch also triggers the reset sequence (without waiting for a
market boundary):

1. Zero day-delta slots
2. Clear frozen cache
3. Force `_load()` immediately
4. Suppress until first fresh poll completes

This ensures the strip never displays mixed real-broker + sim-fabricated P&L.

---

## 5. Data Freshness and Staleness

### Poll cycle

During market hours, the strip refreshes every 30 seconds via `marketAwareInterval(_load, 30000)`.
All three data stores (positions, holdings, funds) are loaded together; any single failure
increments the stale counter.

### Stale indicator

When 2+ consecutive poll cycles return an error:

- CSS class `ps-stale` applies to the strip root
- Background tint darkens to an amber-tinged brown (offline palette)
- No text changes; visual hint only

Recovers immediately on the next successful poll.

### Polling pauses

`marketAwareInterval` pauses overnight outside market-open windows. The strip retains the
last in-session snapshot until the next market open.

### Heartbeat animation

On every successful poll (independent of whether values moved):

- Subtle amber glow on strip border (300ms decay)
- Signals "data just refreshed" without competing with per-cell directional flash
- Fires every 30s even when values are stable (e.g. off-hours, or all positions flat)

### Tick-border shimmer

On real SSE tick arrivals (independent of polls), the strip's border element receives a 
`cell-freshness-pulse` class when an LTP tick exceeds the 0.1% threshold:

- 1px gradient underline sweep animation (sky-300 → indigo-400, left-to-right)
- 0.6s duration via CSS keyframe `freshness-sweep` in `app.css`
- Throttled to 1 Hz (leading-edge) so a 20-symbol tick burst pulses once, not 20 times
- Signals liveness during tick-burst windows via `createFreshnessShimmer` wired to tickBus SSE ticks

---

## 6. Color Coding

### Pill label typography and accent colors

Pill identifiers (P / M / C / H) use class `.ps-agg-k`. **Font size**: `var(--fs-md)` on
desktop, `var(--fs-sm)` on mobile (≤ 380px viewport).

Each label carries its own fixed accent hue so pills are distinguishable without reading
the letter:

| Pill | Label class | Color | Token |
|---|---|---|---|
| P | `.ps-k-p` | Amber | `var(--c-action)` `#fbbf24` |
| M | `.ps-k-m` | Violet | `var(--algo-violet)` `#a78bfa` |
| H | `.ps-k-h` | Cyan | `var(--algo-cyan)` `#22d3ee` |

The C label was removed with the C pill (2026-12). Sky is now used only for the M pill's
Cash slot value (`.ps-cash`), not for a pill label.

### Pill label panel popups

Each pill label (P / M / C / H) is wrapped in `<InfoHint popup panel>` with the pill's
accent color supplied via `accentColor`. Clicking the label opens a **panel popup** — a
richer floating overlay distinct from the compact tooltip style used elsewhere:

- **Background**: `linear-gradient(180deg, #1c2840 0%, #141e33 100%)`
- **Border**: `1px solid var(--algo-amber-border-soft)` + 3px left accent stripe in the
  pill's own color
- **Shadow**: `0 8px 32px rgba(0,0,0,0.6)`
- **Title**: uppercase, 700-weight, in the pill accent color, separated by a thin divider
- **Body**: `var(--fs-sm)`, `var(--algo-slate)`, line-height 1.5

This panel aesthetic is the unified visual language for overlay surfaces in the strip
(the DayPnlBreakup modal previously shared this aesthetic before its removal — see
§Slot 1 Day P&L Breakup modal (REMOVED) above).

#### NavBreakdown TOTAL row styling

All four NavBreakdown grids (P, M, C, H) apply consistent TOTAL row styling (Sep 2026, 
commit 27a8e442): each grid's `getRowClass` callback checks `p.data?.account === 'TOTAL'` 
and applies the `totals-row` CSS class. The class renders an amber background (22% opacity 
overlay on `#1d2a44`) with amber top/bottom borders, matching the PerformancePage and 
Derivatives legs grid TOTAL row visual treatment. This unified styling reinforces the 
aggregate row across all breakdown grids.

### Broker connection chip popup

Clicking the **broker connection chip** (showing "5/5" when all accounts are healthy, or 
a lower count / red state when degraded) opens the `BrokerHealthBadge` modal. The modal 
body previously used hand-rolled CSS grid rows; as of commit 7ccb2e50, it now uses 
ag-Grid with these columns:

- **Status dot** — visual health indicator (green / amber / red circle)
- **Account** — broker account identifier (masked format)
- **Broker** — broker name (Kite / Dhan / Groww)
- **Status badge** — text label (green/amber/red) matching dot color
- **Reason** — explanation when degraded (e.g. "no quote in 5min", "auth stale")
- **Last Good** — timestamp of last successful quote/order operation

**Grid setup** (commit 7ccb2e50):
- Uses `createGrid()` + `ag-theme-quartz ag-theme-algo` class
- `mkBaseGridOpts()` + `domLayout: 'autoHeight'` for adaptive height
- `onRowClicked` handler opens activity modal (`openActivityModal('conn')`)
- Account column injects `--acct-stripe` via `cellStyle` — DJB2 hash 
  (same palette as PerformancePage) renders as 3px colored left-border stripe per row

File changed: `frontend/src/lib/BrokerHealthBadge.svelte`

### Per-slot info hints

Each slot value (except the clickable Day P&L) has an **ⓘ** icon immediately to its
right, using the parent pill's accent color. The icon is low-opacity (0.5) at rest,
full-opacity on hover OR while pinned open. Behavior:

- Hovering the icon shows a transient preview of the panel — moving the mouse away hides it again, nothing persists.
- Clicking the icon pins the panel open — it now survives the mouse moving away.
- Clicking the icon again, clicking elsewhere, or pressing Escape dismisses the pinned panel.
- Hovering a DIFFERENT slot's icon while one panel is pinned open does not close the pinned one (previews are independent of the pinned state).
- Touch devices: tapping pins directly, with no preview phase first (there's no hover concept on touch).
- The popup panel describes what the slot measures and how the value is computed.

Slot hint content by position:

| Slot | Title | Content |
|---|---|---|
| P:1 Day Market P&L | "Day Market P&L" | Live tick price − prev close × net qty across all accounts. New intraday positions (overnight_quantity=0) use pnl directly. |
| P:2 Day Model P&L | "Day Model P&L" | Portfolio-wide model-derived Day P&L move, frozen-vol Black-Scholes/Black-76 reprice since this morning's baseline. Distinct from P:1 (actual market move). |
| P:3 Lifetime P&L | "Lifetime P&L" | Cumulative P&L since position opened. Includes realised + unrealised. |
| P:4 Expiry P&L | "Expiry P&L" | Projected P&L at expiry using lognormal model. Shows what the F&O portfolio returns if held to expiry at current spot. |
| M:1 Available Margin | "Available Margin" | Cash deployable right now for new orders. = Total margin − used margin. Updated after every order fill. |
| M:2 Total Margin | "Total Margin" | Full collateral picture across all accounts. = Available + margin blocked for open positions. |
| M:3 Cash | "Cash" | Live deployable cash (buying power) across all accounts. |
| H:1 Holdings Today MTM | "Holdings Today MTM" | Live LTP − prev close × qty for all long-term holdings. Intraday MTM only; excludes overnight positions. |
| H:2 Holdings Value | "Holdings Value" | Current market value of all holdings (ltp × qty from live feed; same cache as MarketPulse). Falls back to broker cur_val when LTP unavailable. |
| H:3 Holdings Lifetime P&L | "Holdings Lifetime P&L" | Cumulative P&L since purchase. (current price − avg cost) × qty, all holdings. |

### Slot differentiation within pills

Within each pill, slot 1 (primary / available) uses the **bright** variant of the accent
and slot 2+ (secondary / total) uses the **pastel** (dim) variant — so the more actionable
figure reads louder:

**M pill (Margin)**

| Slot | Class | Color | Notes |
|---|---|---|---|
| M:1 available | `.ps-margin` | Bright violet `#c084fc` | Deployable capacity |
| M:2 total | `.ps-margin-dim` | Pastel violet `var(--algo-violet-text)` `#d8b4fe` | Full capacity |
| M:3 cash | `.ps-cash` | Bright sky `#7dd3fc` | Deployable cash (former C pill slot 1). Sky, not violet, so it reads as cash inside the M pill |

**H pill (Holdings)**

| Slot | Class | Notes |
|---|---|---|
| H:1 today MTM | `.ps-pos` / `.ps-neg` / `.ps-flat` | Bright green/red — same P&L palette as P pill |
| H:2 current value | `.ps-cash` | Sky blue — non-directional market value |
| H:3 lifetime P&L | `.ps-pos-dim` / `.ps-neg-dim` / `.ps-flat` | Pastel green `var(--algo-green-text)` / pastel red `var(--algo-red-text)` |

### Directional P&L

- **Positive** (P:1, P:2, P:3, H:1, H:3 > 0): bright green (`ps-pos`, `var(--c-long)` `#4ade80`)
- **Negative**: bright red (`ps-neg`, `var(--c-short)` `#f87171`)
- **Flat** (= 0): muted slate (`ps-flat`)
- **Lifetime dim** (H:3): pastel green `#6ee7b7` / pastel red `#fecaca` via `ps-pos-dim` / `ps-neg-dim`

### Non-directional values

- **Expiry profit** (P:4): amber action palette (`ps-exp`, `var(--c-action)`), neutral/time-bound signal
- **Day Model P&L** (P:2): sign-coloured like P:1, but italic + dashed underline (`.ps-model`)
  so it reads as a model estimate, not an actual move
- When a normally-positive slot (M:1, M:2, M:3) goes negative: flips to `ps-neg` (red)

### Stale state

- Background darkens to brown when `_staleFailCount >= 2`
- Border softens to orange-tinted amber
- Text colors unchanged; visual hint only

### Mobile trailing clip

`.ps-strip` uses `padding: 0 0.75rem 0 0.5rem` — the 0.75rem right padding ensures
H pill's last slot does not clip against the viewport edge when the strip overflows
horizontally on narrow screens.

---

## 7. Edge Cases

### No positions or holdings

- P pill shows `0.0 / —  / 0.0 / 0.0` (slot 2 Day Model P&L is `—` only when no F&O leg makes a
  contribution at all — an equity-only or empty book; see §1 slot 2 for the F&O-scoped
  actual-Day-P&L fallback a leg with no resolved `model_day_pnl` now gets instead of being skipped)
- H pill shows `0.0 / 0.0 / 0.0`
- M pill reflects margin capacity (typically all available); slot 3 shows broker cash only

### Derivatives closed legs and partial-close P&L

When an F&O position is partially or fully exited during the day, the closed contracts' 
realized P&L must appear in the P:4 (EXP) slot immediately.

**Closed leg (qty = 0)**: The entire position is gone; `leg.pnl` or `leg.realised` contains 
the full locked-in profit. EXP reads this field directly — no spot calculation needed.

**Partially closed leg (qty ≠ 0)**: Some contracts are still open, others closed earlier. 
EXP adds two components:
- Current intrinsic of remaining contracts via `expiryPnl(leg, spot)`
- Locked-in P&L from the closed portion via `leg.realised`

Without the `+ leg.realised` term, partial closes would show only the remaining intrinsic, 
missing the realized gain/loss from the exited contracts — causing EXP to diverge from 
the true all-in position profit.

### Market just opened (0 poll cycles complete)

- Day-delta slots (P:1, H:1) show 0 until the first successful poll lands
- Gate via `_openTransitionStamp` snapshot: display suppressed while `_pollCycleStamp <= _openTransitionStamp`
- Prevents yesterday's stale `day_change_val` (from prior session close) from painting briefly

### baseDayPnlForPosition formula

The `baseDayPnlForPosition(p)` helper (in `frontend/src/lib/data/nav.js`) computes the intraday 
profit/loss delta for a position using two-tier resolution:

**Primary path** (when `prev_settlement_pnl` is available):

```
day_delta = pnl − prev_settlement_pnl
```

where `prev_settlement_pnl` is yesterday's cumulative P&L for that `(account, symbol)` 
pair, sourced from the `daily_book` table (the `total_pnl` snapshot from the prior session close).

**Fallback** (for positions opened today, not yet in `daily_book`):

```
day_delta = pnl − overnight_quantity × (close_price − average_price)
```

This fallback handles new intraday positions by subtracting the opening-session unrealized 
P&L from the current total, leaving only today's delta. When `overnight_quantity = 0`, 
this reduces to `pnl` itself (the full intraday gain/loss for a new position).

**New-position today escape hatch** — When market is open AND live LTP is available AND 
`close_price = 0` (missing prior session close) AND average_price > 0 AND quantity ≠ 0 AND 
`overnight_quantity = 0` (intraday new position), the formula returns `(live − average_price) 
× quantity` — computing day P&L from entry price. **Guard condition `oq === 0`** ensures 
this only fires for intraday positions opened today. Overnight positions with `close_price = 0` 
(incomplete snapshot or connection gap) fall through and return 0 — honest unknown, not 
lifetime P&L. Prevents confusion between intraday entry cost and absent prior session close.

**Case 4 (stale close guard)** — When `close_price <= 0` (broker returned zero or missing
prev_close), `baseDayPnlForPosition` returns 0. When `close > 0` and `dcv === 0`, returns
`pnl − oq×(close−avg)` regardless of whether `close === ltp`. The earlier `close === ltp`
guard was a regression (removed 8474a17e) — it incorrectly zeroed realized P&L when the
broker hadn't refreshed `close_price`. Source: `frontend/src/lib/data/nav.js:109`.

Applied consistently across PositionStrip, MarketPulse, and derivatives surfaces for 
accurate session-relative P&L reporting.

**Snapshot path parity (closed hours)** — As of July 2026, `_positions_snapshot` (the 
closed-hours read path) now populates `prev_settlement_pnl` from a second SQL query that 
fetches yesterday's `daily_book` entry per `(account, symbol)`. This enables Branch A 
(the primary `pnl − prev_settlement_pnl` formula) for overnight positions viewed during 
closed hours (e.g. MCX overnight window, weekend). Day P&L is now identical whether the 
position is read during market open (live path via `_backfill_prev_settlement_pnl`) or 
after close (snapshot path). See [DESIGN_GUIDE.md §21.5.5](DESIGN_GUIDE.md) for technical details.

### Auth outage or broker connection loss

- Strip retains last-good values from successful poll
- Stale indicator appears after 2 consecutive failures
- M/C totals now use include-not-exclude logic (2026-09 fix): when any account becomes
  stale/degraded, margin and cash aggregates sum whatever rows are actually present
  (including stale accounts with their backend-substituted last-known-good values) rather
  than freezing to a remembered scalar. Only returns `—` when `fundRows` is null/empty
  (genuinely unknown state, no poll yet); after the first successful poll, values persist.
  Accounts with no LKG at all simply absent from the sum, yielding a partial total, never
  causing the cross-account aggregate to collapse. See `fundsAggregate.js` helpers and
  `PositionStrip.svelte:fmtMoney` (line 579) for null-guard rendering.
- Strip-level `ps-stale` CSS indicator (amber tint after 2 poll failures) is separate from
  per-account `account_stale` row flag (via `fundsStore.meta.degraded`). The former is a
  poll failure; the latter is a backend-flagged substitution — do not conflate the two.

### Closed-hours display after restart

- `daily_book` snapshot from prior session close persists in DB
- Strip reads it on mount and displays snapshot values
- `_load()` pulls from `daily_book` snapshot during closed hours (via `closed_hours_or_broker()`)
- Survives restarts; no localStorage gymnastics needed

---

## 8. Test Coverage Map

### Playwright (frontend)

- **Slot alignment**: P pill renders slot 1 / slot 2 / slot 3 / slot 4 with correct delimiters; M pill renders three slots (Available / Total / Cash) and no standalone C pill exists
- **SSOT synchronization**: P:1 matches MarketPulse Positions TOTAL row Day P&L; P:3 matches Positions TOTAL P&L
- **Day Model P&L (P:2)**: `.ps-model` class present; shows `—` (null) only when no row makes a contribution (e.g. pure-equity book), never `0`; an F&O row with no resolved `model_day_pnl` falls back to its own actual Day P&L rather than being skipped (2026-12-03); same value across NavStrip and any other reader of `portfolioAggregates.modelDayPnl`; the P-pill breakdown popup (`NavBreakdown.svelte`) sums the same per-row `modelDayPnlContribution()` values per account
- **Holdings slots**: H:1, H:2, H:3 match Holdings grid TOTAL row values
- **H:1 live recomputation**: When holding LTP available (SSE tick or `h.last_price` fallback), computes `(ltp − close) × qty`; uses `previous_close` as price reference; post-settlement guard skips formula when `|ltp − close| ≤ 0.005` and falls back to snapshot `day_change_val`
- **H:1 fallback path**: When no live LTP available (cold-cache, unwatched equity), displays snapshot `day_change_val` directly
- **EXP slot (P:4)**: F&O positions only; excludes equity; closed legs show realized P&L; partial-close legs add intrinsic + realised
- **Freeze behavior**: During closed hours, slots show non-zero as_of values; animations suppressed
- **Stale indicator**: CSS class `ps-stale` appears after 2 broker errors; disappears on recovery
- **Color consistency**: Positive/negative values use correct palette across all slots
- **Heartbeat and tick-border**: Animations fire correctly on poll cycles and SSE ticks
- **New-position day P&L**: New intraday position (oq=0) with missing close_price shows correct P:1 value via `(live − avg) × qty` escape hatch; overnight positions (oq≠0) with missing close_price return 0
- **Closed-leg EXP**: Fully exited F&O leg (qty=0) contributes `p.pnl` to EXP; not skipped
- **Partial-close EXP**: Partially exited F&O leg (qty≠0) adds realised + intrinsic to EXP
- **Exp P&L SSOT convergence**: PositionStrip (NavStrip P:4 slot) and derivatives page 
  (`/admin/derivatives` Exp P&L column) both read from `underlyingSpotStore`; when an 
  option position updates its LTP tick, both surfaces see the same intrinsic-value 
  computation via `getUnderlyingSpot(root)`; verify no divergence between strip and 
  grid even during high-frequency tick bursts
- **NavBreakdown header**: Click P/M/H label → panel opens with canonical-modal-header bar showing correct title ("Positions P&L" / "Margin" / "Holdings"); M panel includes a Cash column; close button inside header; no floating close button
- **Panel popups (Round 6)**: Click P/M/H label → panel opens with accent-colored title, left-border stripe, and gradient background; accent color matches pill identity
- **Per-slot info hints (Round 6)**: Hover any slot's ⓘ icon → preview panel appears (transient, not pinned); move mouse away → preview disappears; click the icon → panel pins open with correct title and description; click again, click elsewhere, or press Escape → panel closes; hovering a different slot's icon while one is pinned does not close it.
- **BrokerHealthBadge ag-Grid**: Click broker connection chip (5/5 or degraded count) → modal opens with ag-Grid showing account rows; grid columns render: status dot | Account (with 3px colored left stripe via --acct-stripe) | Broker | Status badge | Reason | Last Good; verify stripe color matches PerformancePage palette for same account; row click opens activity modal
- **Account stripe styling**: NavBreakdown and BrokerHealthBadge grids both apply `--acct-stripe` via `cellStyle` (DJB2 hash, same palette as PerformancePage); verify 3px left-border stripe renders for each account row with consistent color across all grids

### Backend (Python)

- **baseDayPnlForPosition()**: Computes day delta from `prev_settlement_pnl` (primary) or fallback `oq × (close − avg)` formula
- **Daily book snapshots**: Idempotent UPSERT; survive across restarts; correct as_of stamp; supplies `prev_settlement_pnl` lookup
- **Closed-hours routes**: `/api/positions`, `/api/holdings` return snapshot with `as_of` when market closed
- **Holdings snapshot day_change_val**: `_build_holding_row_from_snapshot` reconstructs day P&L using `previous_close` (primary reference) when available; mirrors frontend live-recomputation formula via `(ltp − previous_close) × qty`; fallback to `(ltp − prev_ltp) × qty` when `previous_close` absent; final fallback to broker snapshot `day_pnl` when both prices unavailable
- **Margin aggregation**: `/api/funds` sums avail_margin and used_margin correctly across accounts
- **Long options cash**: Premium tied up in current holdings computed correctly (avg × lot_size × num_lots)

---

## Change log

| Date | Change |
|---|---|
| 2026-12-04 | refine(nav): Kite futures term now uses today-only M2M (`m2m`/`day_change_val`) for an overnight-carried leg, `pnl` only when opened same-session — working assumption, flagged UNVERIFIED pending an operator diagnostic. Added `nav_cash`/`nav_positions` additive reconciliation fields to `by_account`/`NavByAccountRow`. Confirmed propagation to `auth.py`/`investor.py`/`background.py`. Flagged (not fixed): broker-kind cold-registry default risk, intraday cash-flow gaps, equity-segment-only margins fetch. Files: `backend/api/algo/nav.py`, `backend/api/routes/nav.py`. |
| 2026-12-03 | fix(nav): Kite real-cash NAV fix — supersedes the 2026-11-30 covered/uncovered branch for which formula a Kite account uses. Fixed two confirmed live defects: (A) v5 substituted real cash for the Console-synced `cumulative_realized_pnl` figure; (B) a same-day-closed Kite position (realised always 0) contributed nothing. New formula, Kite only: `holdings_mtm + kite_positions_mtm + kite_cash`, keyed on broker identity not coverage. Dhan/Groww unchanged. See §2 "NAV aggregate — per-account formula". Files: `backend/api/algo/nav.py`. |
| 2026-10-07 | fix(nav): 08:00 fallback path now sets ltp and prev_close together (commit 8b7dca73) — `fix_daily_book_prev_close()` fallback (when settlement_map unavailable) now sets `ltp` alongside `prev_close` in new-session mode (≥08:00 IST). Previously only `prev_close` was set in fallback, causing stale ltp and ~0.5–2 bps visible mismatch between LTP and P.Close immediately after 08:00 transition. See §4 "Snapshot Freeze and Reset" subsection "08:00 IST Transition: Settlement Price Alignment." File: `backend/api/algo/daily_snapshot.py` (line 1227). |
| 2026-07-11 | v1.0 initial spec from codebase implementation |
| 2026-07-13 | EXP Slot spec: documented closed-leg (qty=0) handler; partial-close realized P&L (`leg.realised`) in open-leg formula |
| 2026-07-18 | Color coding: per-pill label accents (P=amber, M=violet, C=sky, H=cyan); slot bright/dim differentiation for M, C, H pills; mobile trailing-clip padding note |
| 2026-07-19 | Round 6: InfoHint `panel` mode spec (gradient bg, accent left border, titled header); per-slot ⓘ hover hints for all 10 slots; corrected M and C accent hex values; font-size upgrade for `.ps-agg-k` (xs→sm desktop, 2xs→xs mobile/380px); `frontend/src/lib/InfoHint.svelte` + `PositionStrip.svelte` updated |
| 2026-07-22 | Pill label click-to-breakdown: clicking any P/M/C/H label opens NavBreakdown panel overlay (fixed below NavStrip, min(28rem, 100vw) width); dismiss via Escape or click-outside; typography note: `.ps-agg-k` uses `var(--fs-md)` (desktop) / `var(--fs-sm)` (mobile) |
| 2026-08-11 | H slot 2 (Holdings Value): now reads from `pulseHoldingsStore` (shared SSOT with MarketPulse); formula: `ltp × qty` from symbolStore, fallback to `h.cur_val` (matches `finalizeRows` in `pulseUnified.js:697`); NavStrip and MarketPulse never diverge on holdings value |
| 2026-08-11 | H:1 SSOT fix: `pulseHoldingsStore` added to `_tickBookPollers()` — NavStrip H:1 (`dispHoldingsToday`) now refreshed every book-poller tick (5s live / 30min closed), eliminating the closed-hours divergence from Pulse Holdings TOTAL |
| 2026-08-13 | H:1 day P&L formula: frontend `_liveHoldingsToday` now uses SSE-tick LTP via `symbolStore` OR fallback to `h.last_price` (for unwatched equities); post-settlement guard (`|ltp − close| ≤ 0.005`) skips formula and uses snapshot `day_change_val`; backend `_build_holding_row_from_snapshot` mirrors formula using `previous_close` as primary reference; ensures closed-hours snapshot path parity |
| 2026-08-14 | v1.2 Holdings day P&L SSOT + realisedToday fix (commit 43771b98): §1 EXP Slot updated — closed-leg formula now uses `leg.realised \|\| leg.pnl` to capture Kite settlement behavior. §2 Data Sources SSOT table refactored — P:1 now references `positionsDayPnlStore` canonical source; H:1 now references `holdingsDayPnlStore` (Aug 2026 new) exporting `{ total, byKey }` at 5s/30min cadence. §3 Live-Tick Delta Correction unchanged. §4 Snapshot Freeze updated. Updated H:1 Holdings Today MTM detailed subsection — realisedToday fallback changed from hardcoded `0` to `brokerDcv` (Aug 2026 fix) ensuring closed-hours grids show correct snapshot day P&L; SSOT section notes `holdingsDayPnlStore` canonical source for nav + grid + dashboard consumption. |
| 2026-08-20 | P:1 SSOT architecture update: `positionsDayPnlStore` now exposes `setFromPulse(byKey, total)` method. MarketPulse computes accurate per-row day P&L using live cq REST poll and writes to store. Getters prefer Pulse-written values when available; fall back to SSE-based computation (4Hz throttle) when Pulse is closed. Eliminates dual-store merge pattern; single-source consumer API unchanged (`total` + `byKey`). |
| 2026-08-21 | H:1 post-settlement guard updated: When `|ltp − close| ≤ 0.005` paise (settlement convergence detected), fallback to broker snapshot `day_change_val` instead of computing `(ltp − close) × qty`. Prevents H slot from showing 0 immediately after NSE/MCX settlement when prices converge and formula would yield spurious result. Guards applied in `frontend/src/lib/data/holdingsDayPnlStore.svelte.js` and `pulseUnified.js:mergeHoldingRows`. Also note: `_brokerHealthWorstState` in `frontend/src/lib/stores.js` now returns 'green' when all accounts are `inactive` (expected post-market state, no quote calls) instead of 'amber', seeding `worstState: 'green'` before first health poll. |
| 2026-08-25 | v1.3 NavBreakdown TOTAL row SSOT + tick-border underline animation (commit b33d056b): (1) NavBreakdown P-pill breakdown TOTAL row now reads `positionsDayPnlStore.total` directly, ensuring it always matches the P:1 pill value exactly, even when MarketPulse pulse-override is active via `setFromPulse`. Added explicit note in §1 Pill label click-to-breakdown. (2) Tick-border shimmer updated: PositionStrip's border element now receives `cell-freshness-pulse` class on each LTP tick exceeding 0.1% threshold; applies CSS keyframe `freshness-sweep` (sky-300 → indigo-400 gradient, left-to-right, 0.6s) via `createFreshnessShimmer` wired to tickBus SSE ticks. §5 Data Freshness and Staleness updated. |
| 2026-08-30 | v1.4 Holdings day P&L guard fix + H:2 three-tier fallback (commit adc5e1f0): (1) H:1 closePx guard updated — removed `closePx === avgCost` condition which incorrectly fell back to broker `day_change_val` on valid trading days when price coincidentally equaled cost basis. New guard: `closePx <= 0` only. When `closePx > 0`, formula always computes `(liveLtp − closePx) × heldQty`. (2) H:2 current value added three-tier fallback in `_liveHoldingsValue`: Tier 1 `symbolStore ltp × qty` (SSE tick), Tier 2 `h.last_price × qty` (prevents invented value when broker sends last_price=0), Tier 3 `h.cur_val` (final fallback). Detailed subsection added in §1. |
| 2026-09-14 | v1.5 Exp P&L spot SSOT consolidation (underlyingSpotStore): (1) New module-level store `underlyingSpotStore.svelte.js` centralizes underlying spot quotes (`{ ROOT: { ltp, day_pct, prev_close } }`). Exported API: `getUnderlyingSpot(root)` (cached LTP or 0), `loadUnderlyingSpots(pairs)` (batchQuote fetch + symbolStore publish), `patchUnderlyingSpot(root, ltp)` (per-tick update). (2) PositionStrip simplified: `_resolveOptionSpot(p.underlying_ltp)` reduced to single `getUnderlyingSpot(root)` call; removed symbolStore fallback chain (3 key attempts). (3) Derivatives page delegates to shared store: `loadUnderlyingQuotes()` → `loadUnderlyingSpots()`, eliminating local state duplication. Both surfaces now read identical spot prices; NavStrip P:3 and derivatives Exp P&L no longer diverge. (4) Update §1 EXP Slot spec: Spot resolution now SSOT-first via store (5s batchQuote + per-tick patches). Added detailed subsection §1.4 "Exp P&L Spot Architecture" documenting store design, refresh cadence, per-tick patching. Updated §2 SSOT table: P:3 row now references `underlyingSpotStore` instead of backend Pass 3 enrichment. Added test case: Exp P&L convergence check. |
| 2026-09-14 | v1.6 positionsDerivedStore unification: (1) New module-level store `positionsDerivedStore.svelte.js` unifies day P&L and expiry P&L computation across all surfaces (NavStrip, Pulse, Derivatives). Store exports `{ total, byKey }` with metrics `{ day_pnl, exp_pnl }` computed on 5s book-poll cadence + immediate postback fill. (2) §1 Pill Layout P:1 and P:3 slots updated — P:1 now reads `positionsDerivedStore.total.day_pnl` (5s cadence, no 4Hz Pulse-driven override); P:3 now reads `positionsDerivedStore.total.exp_pnl` (5s cadence). (3) §1.2 EXP Slot specification refactored: formula unchanged (open: intrinsic + realised, closed: realised || pnl), but **SSOT updated** to store reads instead of backend computation. Cadence changed from "4Hz throttled" to "5s book-poll + immediate postback". Spot resolution via `underlyingSpotStore.getUnderlyingSpot(root)` unchanged. (4) §2 Data Sources SSOT table refactored: P:1 entry now documents store-driven workflow (no `setFromPulse` override); P:3 entry details exp P&L computation and spot sourcing from `underlyingSpotStore`. (5) §1.4 new subsection "Positions Derived Store" comprehensive documentation — purpose, module path, data structure, cadence, data flow, consumers (PositionStrip P:1/P:3, Pulse grids, Derivatives page). All surfaces now converge on single `positionsDerivedStore` SSOT; 5s refresh cycle + immediate fills eliminate cross-page divergence. |
| 2026-09-18 | v1.7 Day change percentage (`chg_pct`) architecture (commit d8633d4e): (1) New helper `dayChangePct(dayPnl, prevMv)` exported from `frontend/src/lib/data/nav.js` — pure function returning `(dayPnl / prevMv) × 100` or `null` when `prevMv ≤ 0`. Lives only in nav.js. (2) `positionsDerivedStore.byKey[sym]` shape expanded — each symbol entry now includes `{ day_pnl, exp_pnl, extrinsic, pnl, prev_mv, chg_pct }`. `prev_mv` = reference market value (prev_close × \|qty\|, or avg if prev_close=0); `chg_pct` = `dayChangePct(day_pnl, prev_mv)` computed once per symbol at 4Hz. (3) §1.4 "Positions Derived Store" subsection expanded — data structure documentation updated to include `extrinsic`, `prev_mv`, `chg_pct` fields; per-symbol `prev_mv` SSOT description; per-symbol `chg_pct` computation detail; new paragraph on `dayChangePct()` helper (formula, guard, usage). (4) All surfaces (derivatives legs, MarketPulse positions, pulseColumns) read `byKey[sym].chg_pct` directly — no surface re-computes percentage; single computation source prevents divergence. |
| 2026-09-20 | v1.8 NavBreakdown P-slot per-account day P&L + TOTAL row styling (commits 42b5573b, 27a8e442): (1) **Per-account data source change** (commit 42b5573b): Each NavBreakdown P account row now reads `positionsDayPnlStore.byAccount[acct.toUpperCase()]` (live-LTP-aware via `portfolioStore._posAgg`) instead of computing `baseDayPnlForPosition(p)` on raw broker rows. `portfolioStore.positions.byAccount` accumulates `p._day_pnl` per account in the same pass as `byKey`, keyed uppercase with a `'TOTAL'` entry for grand total. P-slot per-account values now match Pulse positions values exactly, eliminating stale `day_change_val` gaps. (2) **TOTAL row styling** (commit 27a8e442): All four NavBreakdown grids (P, M, C, H) now use `getRowClass: p => p.data?.account === 'TOTAL' ? 'totals-row' : ''` to apply `totals-row` CSS class (amber 22% opacity bg overlay on `#1d2a44` + amber top/bottom borders) to TOTAL rows, matching PerformancePage and Derivatives legs grid styling for visual consistency. Updated §1.2 "Pill label click-to-breakdown" and §6 "Pill label panel popups" subsections with per-account data flow and new TOTAL row styling subsection. |
| 2026-09-22 | v1.9 NavBreakdown header + BrokerHealthBadge ag-Grid (commit 7ccb2e50): (1) **NavBreakdown modal header** (commit 7ccb2e50): The breakdown panel now uses `canonical-modal-header` bar with slot-mapped title (P → "Positions P&L", M → "Margin", C → "Cash", H → "Holdings"). Close button moved inside header (no longer floating position:absolute). Updated §1.1 "Pill label click-to-breakdown" with header spec. Files: `frontend/src/lib/PositionStrip.svelte`, `frontend/src/lib/NavBreakdown.svelte`. (2) **BrokerHealthBadge modal ag-Grid** (commit 7ccb2e50): Broker connection chip popup now uses ag-Grid instead of hand-rolled CSS grid. Grid includes columns: status dot, Account, Broker, Status badge, Reason, Last Good. Uses `createGrid()` + `ag-theme-quartz ag-theme-algo` + `mkBaseGridOpts()` + `domLayout: 'autoHeight'`. Account column injects `--acct-stripe` via `cellStyle` (DJB2 hash, same PerformancePage palette) → 3px colored left-border stripe per row. `onRowClicked` opens activity modal. New §6 subsection "Broker connection chip popup" documents grid setup and styling. File: `frontend/src/lib/BrokerHealthBadge.svelte`. |
| 2026-09-22 | v2.0 NavBreakdown column widths + styling (commit 516937c5): (1) **NavBreakdown column widths reduced ~20%** (commit 516937c5): Account column width 76→60, minWidth 60→48, maxWidth 92→74. Flex columns minWidth 80→64. utilPct column minWidth 64→52. Tighter grid optimizes space on smaller viewports while maintaining readability. Updated §1.1 subsection in table layout details. File: `frontend/src/lib/NavBreakdown.svelte`. |
| 2026-09-29 | v2.1 M/C funds aggregation include-not-exclude fix (commit bc7526f9): Real-money defect where any single stale account froze entire cross-account margin/cash totals to a remembered scalar (or 0 on page-load, hiding real capital). Fix: `fundsAggregate.js` helpers (`sumMarginAvail`, `sumMarginTotal`, `sumLiveCashTotal`) now sum every non-TOTAL row actually present, including stale accounts with backend-substituted last-known-good values. Only returns `null` (displays `—` via `fmtMoney`) when `fundRows` is null/empty (genuinely unknown, no poll yet). Backend `FundsRow` fields now `float\|None` to preserve missing-vs-zero distinction (see CLAUDE.md "Alert evaluation and latching"). Updated §7 "Auth outage or broker connection loss" to document new aggregation semantics and distinguish strip-level `ps-stale` poll-failure indicator from per-account `account_stale` row flag. Files: `frontend/src/lib/data/fundsAggregate.js`, `frontend/src/lib/PositionStrip.svelte`, `backend/api/routes/funds.py`, `backend/api/schemas.py`. |
| 2026-10-04 | InfoHint hover-to-open behavior removed app-wide (commit e4094945) — all info hints are now click-only; NavStrip per-slot hints section updated to match; `showOnHover` prop no longer exists. |
| 2026-10-04 | InfoHint hover-preview + click-to-pin redesign — hover now shows a transient preview (mirrors OptionsPayoff chart tooltip), click pins the panel open; replaces the pure click-only model from the previous entry; NavBreakdown (value-click) unaffected. |
| 2026-11-30 | v2.2 NAV aggregate per-account formula (commit `a207434e5`): new §2 subsection "NAV aggregate — per-account formula". Covered accounts (Kite, real `broker_pnl_history` coverage) use v5 (`cumulative_realized_pnl` replaces the day-scoped realised leg, cash excluded); uncovered accounts (Dhan, Groww) use the unchanged v4 formula. `nav_formula` field added per account. `understated` no longer triggers on missing P&L history sync. Known limits: gross of charges, Kite coverage from 2026-04-01, `cash_flows_net` placeholder at 0.0. Files: `backend/api/algo/nav.py`, `backend/api/routes/nav.py`. |
| 2026-12-01 | v2.3 NavStrip restructure: (1) standalone C pill removed; Available Cash is the third value of the M pill (§1 M pill, §2 SSOT, §6 colours). NavBreakdown M-panel gained a Cash column. (2) P pill gained slot 2 "Adjusted Market Change" (`.ps-theo`), a theoretical frozen-vol Day P&L move from `PositionsResponse.theoretical_daily_loss`; slots 3 and 4 are Lifetime and Expiry. Null, never 0. (3) FIRM NAV card on `/performance`: Day P&L, Realized and Unrealized open a centred breakdown popup (`NavCardBreakdown.svelte`), reconciled to the card total. (4) `portfolioAggregates.unrealizedTotal` and `todaysClosedRealized` are shared live getters, with per-account maps, in `portfolioStore.svelte.js`. Files: `frontend/src/lib/PositionStrip.svelte`, `frontend/src/lib/NavBreakdown.svelte`, `frontend/src/lib/NavCard.svelte`, `frontend/src/lib/NavCardBreakdown.svelte`, `frontend/src/lib/data/portfolioStore.svelte.js`, `frontend/src/lib/data/marketDataStores.svelte.js`, `backend/api/schemas.py`. |
| 2026-12-01 | v2.3.1 FIRM NAV breakdown popup follow-up (commit `f07025c56`): (1) popup gated to `isLoggedIn` — anonymous visitors still see the FIRM NAV figures, just not the per-account drill-down. (2) Popup palette now matches the mounting page's theme (`theme` prop resolved from the DOM ancestor at click time) instead of the hardcoded dark/algo look — `/performance` renders the public cream palette (`ag-theme-ramboq` grid). (3) NavStrip's `.ps-strip-scroll` gap widened 0.6rem → 1rem so the P/M/H pill groups read as clearly separated. Files: `frontend/src/lib/NavCard.svelte`, `frontend/src/lib/NavCardBreakdown.svelte`, `frontend/src/lib/PositionStrip.svelte`. |
| 2026-12-02 | v2.3.2 P pill slot 2 renamed "Adjusted Market Change" → "Theoretical Day P&L" (operator: "Is it the adjustment or theoretical day p&l. I want to see theoretical day p&l"), everywhere the label appears — InfoHint tooltip, the slot's own `title` attribute, code comments, this spec. The stale "not yet wired to live data" title text was also corrected (the field has been live since 2026-12-01). The P-pill breakdown popup (`NavBreakdown.svelte`, opened by any of the four P-pill values) now also references the current Theoretical Day P&L total in its caption footnote, reconciled from the same `portfolioAggregates.theoreticalDailyLoss` getter the pill itself reads — it is a portfolio-wide scalar with no per-account breakdown, so it is a caption figure, not a 4th grid column. Files: `frontend/src/lib/PositionStrip.svelte`, `frontend/src/lib/NavBreakdown.svelte`, `frontend/src/lib/data/portfolioStore.svelte.js`. |
| 2026-12-02 | v2.3.3 NavStrip's Exp P&L (P:4) now reads the real settlement-anchor contract for a HELD GOLD/GOLDM/SILVER/SILVERM position, same as the Payoff chart marker, instead of always front-month — `getUnderlyingSpot(root, anchorTs)` gained the optional `anchorTs` param, threaded from `PositionStrip.svelte`'s own `_loadUnderlyingSpots()` anchor subscription. See `docs/specs/PULSE_SPEC.md` §17.1 (rewritten) for the full cross-surface fix this is one consumer of. Files: `frontend/src/lib/data/underlyingSpotStore.svelte.js`, `frontend/src/lib/PositionStrip.svelte`. |
