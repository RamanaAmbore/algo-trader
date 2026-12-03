# Pulse Page Specification

Single source of truth for the `/pulse` page behavior across all market states, user states,
and data sources. Code, tests, and documentation must stay in sync with this file.

**Version**: 1.30 — 2026-12-02  
**Owner**: Platform  
**Linked files**: `frontend/src/lib/MarketPulse.svelte` · `frontend/src/lib/data/marketDataStores.svelte.js` · `frontend/src/lib/data/positionsDayPnlStore.svelte.js` · `frontend/src/lib/data/holdingsDayPnlStore.svelte.js` · `frontend/src/app.css` · `frontend/src/lib/data/quoteStream.js` · `frontend/src/lib/data/tickStaleness.svelte.js` · `frontend/src/lib/RefreshButton.svelte` · `backend/api/background.py` · `backend/api/routes/quote.py` · `backend/api/routes/watchlist.py` · `backend/api/helpers/snapshot_gate.py` · `backend/api/algo/daily_snapshot.py` · `backend/api/routes/holdings.py`

---

## Contents

1. [Page Overview](#1-page-overview)
2. [Market State Matrix](#2-market-state-matrix)
3. [User State Matrix](#3-user-state-matrix)
4. [Section Specs](#4-section-specs)
5. [Data Source Ladder — DB-First Policy](#5-data-source-ladder--db-first-policy)
6. [Snapshot Preservation Requirements](#6-snapshot-preservation-requirements)
7. [Self-Healing Refresh Cycle](#7-self-healing-refresh-cycle)
8. [Demo Mode Rules](#8-demo-mode-rules)
9. [API Contract](#9-api-contract)
10. [Test Coverage Map](#10-test-coverage-map)
11. [Pulse Unified Pipeline](#11-pulse-unified-pipeline)
12. [Grid Buckets — Left Column](#12-grid-buckets--left-column)
13. [Grid Buckets — Right Column](#13-grid-buckets--right-column)
14. [Column Definitions](#14-column-definitions)
15. [Row Grouping (postSortGroups)](#15-row-grouping-postsortrgroups)
16. [LTP Tick Flash](#16-ltp-tick-flash)
17. [Derivatives P&L Formula (EXP)](#17-derivatives-pl-formula-exp)
18. [Sparklines](#18-sparklines)
19. [Symbol Context Menu](#19-symbol-context-menu)
20. [Watchlist Management](#20-watchlist-management)
21. [Account Multi-Select](#21-account-multi-select)
22. [Persistent Cache Layer](#22-persistent-cache-layer)
23. [Closed-Hours Snapshot Behavior](#23-closed-hours-snapshot-behavior)
24. [CardControls Cluster](#24-cardcontrols-cluster)
25. [Stale-While-Revalidate Bridge for DataStore Updates](#25-stale-while-revalidate-bridge-for-datastore-updates)
26. [Column Sort Now Respects User Click (postSortGroups Guard)](#26-column-sort-now-respects-user-click-postsortgroups-guard)
27. [Public Performance Page CardControls Color Override](#27-public-performance-page-cardcontrols-color-override)
28. [CSS Directional Flash Tokens](#28-css-directional-flash-tokens)
29. [LTP & Spot & Day % Text-Color Flash](#29-ltp--spot--day--text-color-flash)
30. [Holdings & Positions Exp P&L Column Scoping](#30-holdings--positions-exp-pl-column-scoping)
31. [Tab-Return SSE Reconnect](#31-tab-return-sse-reconnect)
31.1 [Tick Staleness Indicator](#311-tick-staleness-indicator)
32. [Known Defects](#32-known-defects)

---

## 1. Page Overview

MarketPulse is a two-panel grid:
- **Left panel**: Watchlists (Pinned + custom) + Movers (Winners / Losers tabs)
- **Right panel**: Positions + Holdings

Every row carries: Symbol · 5d sparkline · LTP · Avg · Chg% · Close · Qty · O/N Qty · P&L% · P&L · Day P&L.

O/N Qty (overnight_quantity) is a 2026-09 addition. Aggregate rows (TOTAL, by-account summary)
also show Day P&L and Day P&L% — these reconcile with the per-row values, both computed via the
same `baseDayPnlForPosition` baseline-diff formula (see CLAUDE.md "Frontend Day P&L SSOT").
An earlier mid-2026-09 plan to remove per-row Day P&L display was reverted by explicit operator
instruction — only the underlying calculation changed in the 2026-09 redesign, not the per-row
display.

The page is **always populated** — no blank grids, no "—" placeholders. Closed hours show the 
last snapshot with a staleness hint. Empty is a defect.

---

## 2. Market State Matrix

| State | Condition (IST) | NSE data | MCX data |
|---|---|---|---|
| **S1 — Both open** | 09:15–15:30 weekday | Live broker | Live broker |
| **S2 — MCX only** | 15:30–23:30 weekday | Snapshot | Live broker |
| **S3 — Both closed** | 23:30–09:00 + weekends | Snapshot | Snapshot |
| **S4 — Pre-open** | 09:00–09:15 weekday | Snapshot | Live broker |

`closed_hours_or_broker()` source tags: `'live'` · `'snapshot'` · `'snapshot-fallback'` · `'stale-live'`

`_any_segment_open()` fails open (returns `True` on exception).

---

## 3. User State Matrix

| State | Condition | Watchlist | Movers | Mutations |
|---|---|---|---|---|
| **U1 — Authenticated** | JWT present | Own lists | Live or snapshot | All allowed |
| **U2 — Demo (anon)** | No JWT | id=-1 pinned (23 demo symbols) | From `movers_snapshots` | All blocked |

`isDemo = $derived(!$authStore.user)` — reactive, no bridge needed.

---

## 4. Section Specs

### 4.0 Order Entry — CardHeader Layout

The order-entry ticket (LIMIT, MARKET, SL orders) relocates chase toggle and
aggressiveness picker from order body to CardHeader middle zone.

**LIMIT / SL orders**:
- Header left: symbol (read-only)
- Header middle: CHASE toggle + aggressiveness pills (L/M/H)
- Header right: refresh + close buttons
- Body area: live LTP display (from depth WebSocket)

**MARKET orders**:
- Header left: symbol
- Header middle: empty (chase not applicable)
- Header right: refresh + close buttons
- Body: live LTP display

**Rationale**: High-frequency CHASE workflows benefit from one-click toggle placement in 
the header; L/M/H aggressiveness picker selection moves alongside for rapid execution mode 
changes. LTP display relocated to body preserves real-estate balance.

### 4.1 Watchlist

- Authenticated: own lists from DB, LTP via SSE, sparklines polled on tick cadence
- Demo: `GET /api/watchlist/-1` → 23 items from `MARKETS_DEFAULT`
- Empty pinned message: authenticated → "add a symbol via the + button"; demo → "Sign in to add symbols"

### 4.2 Movers

- Open: live broker quotes via `_movers_fetch_quotes_cached()` (30s TTL), NSE rows persisted to `movers_snapshots`
- Closed: `_movers_offhours_response()` → latest `movers_snapshots` row, `captured_at` in response
- Frontend shows "Last updated: `<time>`" in Winners/Losers header when `moversSnapshotAt` is non-null
- Demo: same endpoint as authenticated (movers are not behind a real-account call)
- Demo guard: `get_movers` must check `request.state.is_demo` and return `_movers_offhours_response()` for anonymous

### 4.3 Sparklines

See Section 5 for DB-first policy and fallback ladder.

**Composition** (`compose_sparkline_series(past, today_bars, ltp_val, market_closed)`):

| Inputs | Closed | Series | Reason |
|---|---|---|---|
| past≥1, today or ltp>0 | False | past+today+[ltp] | `live` |
| past≥1, today or ltp>0 | True | past+today+[ltp] | `snapshot` |
| past≥1, ltp=None | True | past+today | `snapshot` |
| ltp>0 only | either | [ltp, ltp] | `ltp_only_flat_pad` |
| single point | either | point+point | `single_point_pad` |
| empty | True | [] | `warm_universe_empty` |
| empty | False | [] | `historical_fetch_fail` |
| ltp≤0 | either | treated as None | — |

**Merge** (`_mergeSparkSeries(cached, fresh)`): cached-with-variation beats flat fresh. `_hasVariation` requires ≥2 differing values.

**Animation**: `is_animating` and `price_source` MUST be copied from API response into row objects (`moversStore.fetcher`, `_publishWatchQuotes`). `_propagateStaleAndSource` called in `mergeMoverRows` and `mergeWatchlistRows`. Rows on a closed exchange must NOT animate.

**Snapshot persistence**:
- `snapshot_sparkline(settled=False)` at `<exch>:close`
- `snapshot_sparkline(settled=True)` overwrites at `<exch>:close_settled` (~15 min later)
- Payload: `{"points": [{"t": "<date>", "ltp": <float>}], "settled": <bool>, "captured_at": "<iso>"}`
- Universe cap: 500 symbols (watchlist + positions + holdings + movers)

### 4.4 Positions & Holdings

- Open: live from broker via `closed_hours_or_broker()` → `'live'`
- Closed: from `daily_book` snapshot → `'snapshot'` with `as_of` timestamp; uses refined filter `AND (qty != 0 OR date = today_ist)` (commits cef00739, 5ac11f56): closed positions from today's IST date appear in snapshot (shown with 'closed' chip + opacity decoration in derivatives legs grid); prior-session closed positions excluded (date != today_ist), only carried-overnight open positions visible

**PositionRow schema (additions Aug 2026)**:
- `previous_close: float = 0.0` — frozen prior-session settlement price from `COALESCE(daily_book.previous_close, daily_book.ltp)` written by `_override_stale_close_from_snapshot()`. Frontend prefers this (official settlement, write-once) over `close_price` (Kite's mutable field) for day P&L computation via `(ltp − previous_close) × qty`. Matches holdings fix (75a335f7); prevents positions day P&L zeroing at NSE settlement
- `is_orphan: bool` — True for the unmatched remainder of `_auto_pair_positions()`'s lot-waterfall (see `pair_group_key` below) — NOT related to `AlgoOrder.parent_order_id` (a separate, order-level pairing concept with no effect on this field). Shown with diamond glyph "◇" badge in Pulse Positions grid and Derivatives Legs grid
- `pair_group_key: str | None` — **auto-detected**, computed by `_auto_pair_positions()` (`backend/api/routes/positions.py`): groups rows by `(account, root_symbol, option_type)` (CE/PE/None — CE never pairs with PE; see §14 "Per-account rows"), waterfall-matches longs vs shorts by quantity (largest first), assigns sequential keys `"P1"`, `"P2"`, etc. per match; the unmatched remainder on a row becomes `orphan_qty` and sets `is_orphan=True`. Has nothing to do with `AlgoOrder.parent_order_id` (a separate order-level pairing concept, used only to suppress TP/template attachment on a child order — see §19). Used by `postSortRows`/`pairGroupSort.js` to keep paired positions adjacent in sort order regardless of column sort direction. Ephemeral — recomputed on every request from the broker book and can reshuffle when fills/quantity change. **Known backend gap (Oct 2026)**: when one row
  waterfall-matches against 2+ counterparties, the backend overwrites its pairing fields on each
  match, so only the last group survives. The frontend re-derives this field via
  `splitPairedLots()` (`frontend/src/lib/data/lotPairSplit.js`) before display, and splits such a
  row into per-group display pieces — see §14 "Lot-split display"
- ~~`pin_group_key`~~ (Oct 2026, **REMOVED 2026-10-17**, commit d760f352) — the operator-persisted manual pin field, its `position_pairs` table, and the `/api/positions/pin` routes were removed per operator decision. Auto-pairing (`pair_group_key`) is unaffected.
- `has_gtt: bool` — True when a valid GTT (target or stop-loss) order is attached to this position (checked at request time). Positions with an active GTT are shown with green "GTT" badge. Highest priority in position-state badge rendering (GTT > auto-paired > orphan)

**Day P&L computation — Snapshot & Live Paths (STALE — snapshot-reading details, 2026-09 redesign)**

**Flagged for review**: The detailed per-row snapshot computation details below describe the 
edge-case rescue machinery (`apply_day_change_backstop`, Case 1-3 branching) which no longer 
feeds Pulse display or account/symbol rollups after the 2026-09 redesign. Snapshot readers 
still apply this logic for per-position correctness, but account-level Day P&L is now driven 
entirely by baseline-diff rollups (see CLAUDE.md "Frontend Day P&L SSOT"). Do not update these 
details without consulting the architect — the branching logic is retained for diagnostics 
but is orthogonal to user-visible Day P&L rendering.

- Snapshot readers recompute `day_change_val` from prior-session EOD reference to ensure 
  correct per-position edge-case fixes after market settlement
- **Positions** (Aug 2026 `_override_stale_close_from_snapshot` fix): `_override_stale_close_from_snapshot()` 
  now queries `COALESCE(daily_book.previous_close, daily_book.ltp)` as the reference close 
  price and writes `previous_close` to ALL matched position rows (matching holdings fix 75a335f7). 
  Frontend `nav.js` prefers `p.previous_close` (frozen official settlement) over `p.close_price` 
  (Kite's mutable field). For snapshot readers in closed-hours mode, `prev_batch` CTE filters 
  and 7-day lookback handle holiday gaps; `day_change_val` recompute uses `(ltp − previous_close) × qty` 
  when `previous_close` > 0; falls back to `(ltp − prev_ltp) × qty` when unavailable
- **Holdings** (Aug 2026): `_HOLDINGS_SNAPSHOT_SQL` includes `prev_batch` CTE (same pattern as positions). 
  `_build_holding_row_from_snapshot()` uses `(ltp - prev_ltp) × qty` when `prev_ltp > 0`. 
  Holdings day P&L during closed hours computed from actual price diff. Fallback to 
  `(ltp - previous_close) × qty` when `prev_ltp` unavailable/zero
- **Per-position display**: Do NOT read `day_change_val` directly on a per-row basis — as of
  the §1 poll-only redesign (round 4), per-row Day P&L must go through `baseDayPnlForPosition`
  (`nav.js`) alone — `livePositionDayPnl` was removed entirely (no live-tick delta term; positions
  Day P&L is purely poll-driven, 5s/30s book-poll cadence), NOT the legacy backstop-derived
  `day_change_val`. Per-row
  Day P&L IS still displayed (a mid-redesign plan to remove it was reverted by explicit
  operator instruction); account-level rollups are ALSO shown alongside it (see CLAUDE.md and
  backend `PositionsResponse.summary`). A parallel `PositionsResponse.symbol_summary` field
  exists on the backend but no frontend surface currently consumes it.
- **Flat row hygiene fix (commit ed63b9fe)**: `_apply_flat_row_hygiene` zeros `day_change_val` 
  ONLY when `abs(pnl) < 0.005` (break-even round-trips). When realised gain/loss exists 
  (pnl ≥ 0.005), `day_change_val` is preserved. Closed overnight futures now retain their 
  correct `day_change_val = pnl` from the backstop (Case 2), fixing missing day P&L on 
  closed overnight F&O positions
- Do NOT use `positions.close_price` (stale overnight); use `daily_book.ltp`
- Orphan cleanup: after-hours snapshots run `_delete_orphan_positions()` on same-day + 
  `_delete_prior_orphan_positions()` on prior-day to remove settled/closed positions (7-day scope)

**Derivatives Legs Grid Candidate Building** (commit 9becba9f):
- F&O positions: skipped if instrument not found in master (expired contract removed by Kite) — prevents stale expired legs in grid
- Equity holdings: skipped if qty=0 (no zero-quantity holdings in leg candidates)
- Proxy-hedge holdings: skipped if qty=0 (no zero-quantity proxy legs in grid)
- Draft positions: skipped if instrument not found in master (no fallback expiry guard for drafts without master entry)

**Broker-specific Day P&L notes**:
- **Groww**: `_normalise_positions()` in `groww.py` pre-computes `day_change_val = (ltp - close) × qty` (guarded: `ltp > 0 and close > 0 and qty != 0`). Groww API does not return `day_change_val` or `day_pnl`, so this computation ensures Day P&L displays correctly on cold-cache page loads instead of showing 0
- **Holdings live-path**: `_override_stale_close_for_holdings` now queries `COALESCE(daily_book.previous_close, daily_book.ltp)` and writes `previous_close` to all holding rows. Frontend prefers `previous_close` (frozen settlement) over `close_price` (Kite's mutable field). `apply_day_change_backstop()` now runs for holdings to handle NSE settlement case where `close_price == ltp` and stored `day_change_val` stales to 0, fixing H slot zeroing after settlement

### 4.4.1 Draft Positions — Selection, Order-Book Relabel, Payoff Toggle (2026-10-21)

Draft positions are hypothetical legs (`source='draft'`) shown in the MarketPulse Positions grid
and the derivatives Legs grid. They never reach a broker. Prior round (`6bf3dfd7`) made them
behave as real positions everywhere except margin, chase, bracket, and close.

**Selecting drafts for bulk clear (replaces the per-row checkbox)**:
- The per-row checkbox (`.draft-select-cb` on MarketPulse, `.cand-draft-select` on the Legs grid)
  is removed.
- **Superseded 2026-10-22 (commit `85a275cd`)**: long-press/right-click on a draft row no longer
  selects it directly. It opens the same unified `SymbolContextMenu.svelte` every other row type
  opens, with "Select for clear" and "Promote to real" as draft-only items inside that menu.
  "Select for clear" is now the only way into selection mode.
- While selection mode is active, a plain click on another draft row toggles it in or out of the
  selection instead of opening the promote ticket.
- The header `Clear Selected Drafts (N)` button is hidden until at least one draft is selected. It
  renders only when `_selectedDraftIds.size > 0` (`.mp-clear-drafts-btn` on MarketPulse; the Legs
  grid header uses the same condition).
- A Cancel (✕) button beside Clear exits selection mode without deleting anything.
- A selected draft row shows a selected-state border/tint on top of the existing pink `row-draft`
  tint. Draft rows carry a hover tooltip: "Right-click or long-press to select for removal".

**OrderBook and LogPanel draft rows (relabel, not hide)**:
- A draft `AlgoOrder` row (`mode='draft'`, `status='OPEN'`) stays visible in the merged order list.
- It renders a `DRAFT` pill (`.mode-pill-draft`) in place of its status badge.
- It is excluded from every status-chip count and classification (Open, Complete,
  Rejected/Cancelled, Held). The single predicate is `isDraftOrderRow()` in
  [`frontend/src/lib/data/draftOrderRow.js`](frontend/src/lib/data/draftOrderRow.js), shared by
  [`OrderBook.svelte`](frontend/src/lib/OrderBook.svelte) and
  [`LogPanel.svelte`](frontend/src/lib/LogPanel.svelte).
- Why relabel rather than hide: a hidden draft is easy to forget. A draft shown as OPEN risks
  being mistaken for a resting broker order. The DRAFT pill keeps it visible and unambiguous.
- Chase visibility is unchanged. Drafts never appear in the active-chases panel
  (`list_active_chases` excludes `mode='draft'`), and the OrderBook chase chip requires
  `attempts > 0`, which a draft never has.

**Derivatives payoff draft toggle (per underlying)**:
- A `DRAFT ON` / `DRAFT OFF` button in the payoff chart's right slot appears only when the
  underlying currently viewed has at least one draft leg.
- State is a `SvelteMap` keyed by the canonical upper-cased underlying. It defaults to ON and is
  session-only (no `localStorage`).
- OFF excludes that underlying's draft legs from the payoff curve, the overlay stat card, Greeks,
  Snapshot, and aggregate totals. The gate is a single predicate: `_isLegEnabled` calls
  `isDraftLegIncluded()` in [`derivativesMath.js`](frontend/src/lib/data/derivativesMath.js).
- The Legs and Positions grid rows show the draft regardless of toggle state, so Clear remains
  available.
- Intended use: toggle OFF for a "what if without this draft" comparison.

### 4.5 Chase Card Status Columns

Active chase rows now display enhanced visual feedback for execution state.

**Symbol column**:
- Pulsing colored dot adjacent to symbol name (green for BUY, red for SELL)
- Dot animation syncs with order lifecycle (stops when chase completes or cancels)

**Age column**:
- Now visible in all layout modes (previously compact-mode only)
- Shows elapsed time since chase order entered the queue

**Countdown timer**:
- Opacity increased for improved legibility (was previously dim)
- Millisecond countdown clearly visible during active execution

**All other columns** (symbol, qty, price, status) — unchanged

### 4.5.1 Cancel Reconciliation — Derivatives Page

When an order is cancelled or rejected via WebSocket `order_update` message, the 
`order_update` handler now immediately calls `loadPositions({ fresh: true })` to refresh 
the Legs grid with the updated broker state.

**Behavior**:
- Status is `CANCELLED` or `REJECTED` → trigger immediate `fresh: true` refresh
- Previously: handler returned without refreshing, leaving stale leg quantities until 
  next poll interval (5–30 seconds)
- Now: users see leg qty update on the same tick the cancel confirmation arrives

**Impact**: Eliminates race conditions where an operator cancels a close order and 
immediately submits a new one; the Legs grid no longer shows stale qty from the cancelled 
order.

### 4.6 Card Controls — CSV Export Button

All ag-Grid cards on `/pulse` and related admin surfaces include a Download button for
immediate CSV export of the current grid view (filtered, sorted).

**Position in CardControls cluster**: Search · **Download** · Collapse · DefaultSize · Fullscreen

**Cards that include Download**:
- Watchlist + Movers sections: Pinned, Winners, Losers (all watch-type grids)
- Positions and Holdings (account grids)
- Derivatives Legs grid (options/futures legs)
- Orders grid (current/filled orders)
- Automation Templates grid (saved agent rules)
- Automation Activity grid (agent execution log)

**Cards that do NOT include Download**:
- Chart cards (no ag-Grid present)
- News / Summary cards (static content, not tabular)

**Behavior**: Clicking the Download icon immediately triggers `onDownload` callback in
`CardControls.svelte`, which calls ag-Grid's export API with the current filter/sort state.

**File naming convention**:
- Pinned/custom watchlist: `watchlist.csv`
- Winners: `winners.csv`
- Losers: `losers.csv`
- Positions: `positions.csv`
- Holdings: `holdings.csv`
- Derivatives legs: `legs.csv`
- Orders: `orders.csv`
- Automation templates: `templates.csv`
- Automation activity: `activity.csv`

**Component**: `GridDownloadButton.svelte` (reusable). Accepts `onDownload` callback prop
passed from `CardControls.svelte` to parent ag-Grid wrapper.

### 4.7 Option Chain Tab — Buy/Sell Button Layout

Strike-adjacency rule: Buy (+) and Sell (−) buttons always cluster toward the strike 
column for optimal scanning.

**Call (CE) side** (left of strike):
- Buttons cluster at the right edge of the cell (immediately adjacent to strike)
- Quote columns (bid/ask/LTP) at outer left
- Button alignment: `justify-content: flex-end`

**Put (PE) side** (right of strike):
- Buttons cluster at the left edge of the cell (immediately adjacent to strike)
- Quote columns at outer right
- Button alignment: `justify-content: flex-start`

**Rationale**: Operators scanning the chain quickly locate buy/sell actions in the same 
visual line as the strike price, eliminating eye travel to distant button zones.

**Two-phase chain grid load** (`OptionChainTab.svelte` + `chain_quotes` endpoint):
- Phase 1 (skeleton): `chain-quotes?und=X&expiry=Y` (no `prices` param) returns strike rows
  immediately from the instruments cache — `bid=null, ask=null`. No broker call. Sub-100ms.
  Grid renders at once; bid/ask columns show `—` placeholder.
- Phase 2 (prices): `chain-quotes?und=X&expiry=Y&prices=1` calls `broker.quote()` and
  overlays live bid/ask/LTP on the already-visible grid when ready (1–30s depending on
  broker load). Uses `AbortController` — cancelled on expiry change to prevent stale overlay.
- `asyncio.wait_for(timeout=30.0)` guards the broker quote call (increased from 10s to
  accommodate UDS + shared rate-limiter + Kite HTTP latency under load).
- `option_quote_key()` returning `None` for unparseable symbols is now guarded; those
  symbols are skipped before the keys list is built.
- Off-market gate: when markets closed, returns empty `rows: []` with populated `expiries`
- `if (!chainExpiry) return;` guard prevents quote effect from firing when expiry unset

### 4.7.1 Expiry Fetch Retry Cap and MCX Instrument Normalization

**Expiry fetch retry cap** (commit `f84dcb2b` — broker resilience fixes):
- `fetchChainExpiries` loop capped at 6 retries × 5s = 30s max hang (reduced from 40
  retries = 200s)
- Defense-in-depth guard when MCX instruments (e.g., CRUDEOIL) are missing from the
  chain expiry index due to name mismatch

**MCX instrument tradingsymbol-prefix normalization fix** (backend):
- Root cause: Kite's master instrument data uses spaced names in the `name` field
  (e.g., "CRUDE OIL") while the frontend sends unspaced tradingsymbols (e.g.,
  "CRUDEOIL")
- Backend now normalizes MCX underlying keys by **stripping trailing digits and
  spaces** from tradingsymbol via `re.sub(r'\d.*', '', tradingsymbol)` when
  building the expiry index (`_build_expiries_index`). This matches the frontend's
  virtual root derivation (`.replace(/\d.*$/, '')`)
- Both `_build_expiries_index` (instruments.py) and `_chain_quotes_build_sym_map`
  (options.py) use the same prefix-derivation logic for consistency
- Fast-path guard: `chain_quotes` endpoint now validates `und in _exp_index` before
  short-circuiting; key-miss falls through to slow-path scan instead of returning
  empty silently
- Result: MCX expiry chains load immediately for all variants (CRUDEOIL, CRUDEOILM,
  NATURALGAS, GOLD, GOLDM, etc.) without name-field dependency; frontend retry cap
  is a safety net only

**`_chainExpiriesLoading` state reset fix**:
- `_chainExpiriesLoading` flag now correctly resets to `false` when `chainUnderlying`
  becomes empty (previously it could remain `true` indefinitely)
- Fixes: "Fetching expiries…" placeholder UI clearing only after timeout or manual
  refresh
- Implemented as: `$effect` watches `chainUnderlying`; clears loading state on empty
  underlying

---

## 5. Data Source Ladder — DB-First Policy

**Requirement**: For sparklines (pinned, positions, holdings, movers), prefer persisted data over broker calls. Yesterday's data in `daily_book` or `ohlcv_daily` is valid and must be used before making a broker network call.

### Sparkline fetch ladder (`batch_sparkline`):

```
1. ohlcv_daily (DB cache, db_only=True)           ← always try first
       If non-empty → use it
       If empty ↓
2. daily_book kind='sparkline' (Tier 4 fallback)   ← use yesterday's snapshot
       If non-empty → use it (even if 1 day old)
       If empty ↓
3. ohlcv_store broker fallback (db_only=False)     ← Kite historical_data REST
       Always use get_historical_brokers()[0] (Kite, not Dhan)
       If non-empty → write-back to ohlcv_daily
       If empty ↓
4. _self_heal_empty_bars (bypass_cache, not in cooloff) ← last resort broker
       If empty → compose with ltp_only_flat_pad or historical_fetch_fail
```

**Rationale**: Broker calls are rate-limited and slow. DB data from yesterday is valid for sparkline shape — the curve from 2 days ago + today's intraday is better than a flat `[ltp, ltp]` line. Tier 4 (`daily_book kind='sparkline'`) must be tried BEFORE broker fallback.

### Quote/LTP ladder:

```
Open hours:  SSE tick → broker.ltp() → _LAST_GOOD_LTP (1h TTL)
Closed hours: daily_book.ltp → _LAST_GOOD_QUOTE (24h TTL) → [empty]
```

---

## 6. Snapshot Preservation Requirements

Close and settlement snapshots are the only source of truth during closed hours. They must be written reliably and survive across restarts.

### Write requirements:

1. **Idempotent UPSERT**: `daily_book` uses `ON CONFLICT (date, account, kind, symbol) DO UPDATE`. Running close snapshot twice produces the same row.

2. **Settled flag sequence**: `_snapshot_close` computes `settled = (event_type == "close_settled")` ONCE above both try blocks. `snapshot_daily_book(settled=settled)` and `snapshot_sparkline(settled=settled)` receive the same value.

3. **Close then settled**: Both `<exch>:close` (settled=False) and `<exch>:close_settled` (settled=True, 15 min later) fire for every exchange (NSE, MCX, CDS). The settled row OVERWRITES the initial close row via UPSERT.

4. **`DISTINCT ON` ordering**: Tier 4 query must be `DISTINCT ON (symbol) ORDER BY symbol, date DESC, settled DESC NULLS LAST` so settled rows win over unsettled same-date rows.

5. **Persistence must not be skipped**: `_snapshot_close` wraps `snapshot_daily_book` and `snapshot_sparkline` in separate try blocks that swallow exceptions — so one failing does not prevent the other. Both blocks MUST exist.

6. **Exchange isolation**: NSE close does not affect MCX snapshot and vice versa. Each exchange fires its own close event.

7. **Movers snapshot on NSE close**: `_force_movers_snapshot` fires on `nse:close` ONLY (not MCX/CDS). MCX close must NOT overwrite NSE movers.

### Read requirements:

1. During closed hours, all routes must serve daily_book snapshots — never attempt a live broker call.
2. `as_of` timestamp must be included in every snapshot response so the frontend can show staleness.
3. Anti-flicker cache (`_stale_live`) serves up to 120s when broker fails mid-session (not applicable to closed hours).

---

## 7. Self-Healing Refresh Cycle

The system must recover from any single-tier failure without operator intervention.

**Expiry-day auto-close background task** (commit cbbe0f23; agent layer consolidated 2026-10-29
— see CLAUDE.md "Expiry pre-close alert + auto-close"): the prod-only `ExpiryEngine.run()`
background task (09:20 IST, unrelated to the agent-engine's own `expiry-day-itm-auto-close`,
which fires per-exchange 25 min before that exchange's own close) re-scans for newly-ITM
expiring positions every 30 minutes (until 15:25 IST), enabling intraday ITM close automation
when positions tick ITM after the initial close snapshot. Both mechanisms route every close
through the same `ExpiryEngine.close_positions()` → `expiry_close_held()` hold-by-default check,
so they cannot double-place a live order even though both can independently attempt the same
close on the same day.

### Failure modes and expected recovery:

| Failure | Recovery |
|---|---|
| ohlcv_daily DB empty (cold start) | Tier 4 daily_book → broker fallback → write-back to ohlcv_daily |
| Broker rate-limited (cooloff) | Serve from ohlcv_daily DB or daily_book snapshot; retry after cooloff |
| Broker returns [] for Dhan (wrong selector) | `get_historical_brokers()[0]` always Kite — Dhan never selected |
| daily_book snapshot missing | _self_heal_empty_bars + ltp_only_flat_pad baseline |
| close snapshot write failed (one exchange) | Next close event retries (idempotent UPSERT) |
| settlement write failed | close_settled re-fires are idempotent; manually triggerable |
| Backfill script outside main API | Write queue workers must be started + drained explicitly |
| KiteTicker stale (30s watchdog) | Auto-failover to next Kite account with 5-min cooloff |
| conn_service restart | Main API reads mmap directly; ticker auto-reconnects |
| API-side local tick poller dead (conn-service mode) | `check_and_heal()` restarts it within 30 s ([BROKER_SPEC §9.1](BROKER_SPEC.md#91-background-task-supervisor)); `TICKS STALE` badge + toast show the gap until ticks resume (§31.1) |

### Refresh cadence (MarketPulse timer rationalization):

MarketPulse reduced from 7 distinct cadences to 4:

| Cadence | Task | Interval |
|---|---|---|
| Book poller | Positions/Holdings refresh | 5s |
| Quotes + movers + sparklines | Market data, top % change | 30s |
| Settings audit | Capability-flag reconciliation | 60s |
| Tick-driven | SSE updates, LTP flash | Sub-second |

### Warm task schedule (self-healing checkpoints):

| Task | Schedule |
|---|---|
| `_task_sparkline_warm` | Startup, 00:30 IST, segment opens |
| `warm_sparkline_cache` | Startup, 08:30 IST |
| `backfill_ohlcv_daily` | Via `POST /api/admin/persistence/backfill` (not standalone script) |
| Ticker universe registration | Startup + segment opens + daily_book union (past 7d) |

### Backfill invariant:

`scripts/backfill_ohlcv.py` MUST call `write_queue.start()` before any fetch, then `await write_queue.drain()` before exit. Running the script standalone without starting the write queue drops all writes silently.

---

## 8. Demo Mode Rules

`isDemo = $derived(!$authStore.user)` — true for anonymous users.

**Always visible**: Pinned (23 demo symbols), Winners/Losers, sparklines, LTPs (same SSE), movers.

**Always hidden** (`{#if !isDemo}`):
- Manage (pencil) button
- "New watchlist" dropdown option  
- Add symbol section
- Per-row × (remove): `_canRemoveHere = ... && !isDemo`
- ↑↓ reorder buttons
- Rename/Delete watchlist buttons
- Context menu "Add to watchlist" and "Remove from watchlist"
- `/` keyboard shortcut

**Backend auth rules** (server-enforced, 401):
- `POST/DELETE/PATCH /api/watchlist/*` — anonymous → 401
- `get_movers` — anonymous → `_movers_offhours_response()` (NOT live broker)

`auth_or_demo_guard` works on both dev and prod branches (no `is_prod_branch()` gate).

---

## 9. API Contract

| Endpoint | Auth | Open | Closed | Demo |
|---|---|---|---|---|
| `GET /api/watchlist/` | Optional | Own lists | Own lists | id=-1 only |
| `GET /api/watchlist/-1` | None | 23 demo symbols | same | same |
| `GET /api/watchlist/movers` | Optional | Live broker | movers_snapshots | movers_snapshots |
| `GET /api/quote/batch-sparkline` | Optional | DB-first ladder | DB-first + daily_book | same |
| `GET /api/positions` | Required | Live broker | daily_book snapshot | N/A |
| `GET /api/holdings` | Required | Live broker | daily_book snapshot | N/A |

**Sparkline response shape**:
```json
{"symbol": "RELIANCE", "exchange": "NSE", "series": [100.0, ...], "reason": "live|snapshot|...", "ltp": 2850.5, "as_of": null}
```
`as_of` is null during live hours; ISO-8601 UTC string for snapshots.

---

## 10. Test Coverage Map

### Backend — covered:
- `test_sparkline_snapshot.py` — snapshot_sparkline (8 tests + 4 new settled/MCX/CDS)
- `test_compose_sparkline_series.py` — compose ladder (14 tests)
- `test_sparkline_closed_hours.py` — Tier 4 fallback (5+ tests)
- `test_batch_sparkline_boundaries.py` — cap, clamp, dual-write (6 tests)
- `test_demo_mode_api.py` — anon read/write guard (18+ tests)
- `test_per_exchange_snapshot_handlers.py` — movers lifecycle, settled sequence

### Backend — gaps:
- DB-first ladder: Tier 4 checked BEFORE broker fallback (not after)
- `batch_quote` closed-hours path end-to-end
- `_serve_closed_hours_batch` with `as_of` timestamp
- GrowwBroker all four `_retry_groww_auth` branches

### Frontend — covered:
- `sparkline.spec.js` — `_mergeSparkSeries`, `_hasVariation`, visual rendering
- `demo_watchlist_guard.spec.js` — mutation guards + positive data assertions
- `pulse_movers_snapshot_timestamp.spec.js` — "as of" timestamp

### Frontend — gaps:
- `is_animating=false` suppresses animation on closed-exchange rows (D3/D4 regression)
- Context menu guard active for anonymous users (D1 regression)
- LTP tail updates live during market open

---

## 11. Pulse Unified Pipeline

The `buildUnified()` compositor (in `pulseUnified.js`) merges positions, holdings, watchlist symbols, 
option underlyings, and movers into a single row array. Every row carries account info, market data 
(LTP, day P&L), and source badges so the same symbol never appears twice across different majors.

**Pipeline stages** (in order):
1. **Watchlist rows** — pinned + user-created lists → `major='pinned'` or `major='watchlist'`
2. **Position rows** — live + intraday-closed; multi-account aggregate; day P&L recompute
3. **Holding rows** — overnight + long-term; same account aggregation; cost basis tracking
4. **Option-underlying anchors** — NFO/MCX/CDS roots; keyed by logical underlying name for Greeks
5. **Mover rows** — top winners/losers; badges existing rows; standalone movers-major rows
6. **Index tag pass** — watched indices (NIFTY 50 → NIFTY) retag `underlying` field for sort grouping
7. **Finalize** — weighted averages, combined avg, day %, directional (position tint), account color
8. **Sort** — major bucket → group order → localeCompare → tier → strike → CE before PE

**Bucket sort order** (controls visible grouping):
- Bucket 1 (pinned): indices + commodities + USDINR — always visible, operator-curated
- Bucket 2 (watchlist): user-created lists; each is a separate tab in the UI
- Bucket 3 (positions): live intraday + overnight positions; account-scoped via multi-select
- Bucket 4 (holdings): long-term holdings; separate account-scoped filter
- Bucket 5 (movers): daily top % movers (winners + losers); gated by market segment open state

**Row shape** (unified rows dict):
```
{
  key: "RELIANCE__pos",                    # unique key = symbol + major suffix
  _majorGroup: "positions",                # pinned|watchlist|positions|holdings|movers
  _majorOrder: 2,                          # numeric sort-order
  tradingsymbol: "RELIANCE",               # uppercase NSE/NFO/MCX symbol
  exchange: "NSE",                         # NSE|BSE|NFO|MCX|CDS|…
  underlying: "RELIANCE",                  # for options; null for spot/cash
  kind: "eq",                              # spot|eq|fut|opt
  strike: null,                            # F&O option strike
  opt_type: "CE" | "PE" | null,           # option type
  expiry: "25JUL2026",                     # option/future expiry (Kite format)
  src: {w: false, h: false, p: true, u: false, m: false},  # source badges (watchlist|holdings|positions|underlying|movers)
  ltp: 2850.5,                             # latest price (SSE or polled)
  close: 2847.0,                           # previous session close
  open: 2842.0,                            # today's opening price
  high: 2865.0, low: 2840.0,              # today's range
  volume: 45_000_000,                      # intraday volume
  oi: null,                                # open interest (F&O)
  bid: 2850.25, ask: 2850.75,             # live bid/ask
  change: 3.5,                             # ltp - close
  change_pct: 0.123,                       # (ltp - close) / close × 100
  day_pct: 0.123,                          # qty-weighted day % directional
  qty_pos: 100,                            # net position quantity
  qty_hold: 50,                            # holdings quantity
  avg_pos: 2800.0,                         # position entry average
  avg_hold: 2795.0,                        # holdings entry average
  avg_combined: 2798.33,                   # weighted average (pos+hold)
  pnl: 5250.0,                             # lifetime P&L
  day_pnl: 150.0,                          # today's P&L
  accounts: Set(["ZG0790", "ZJ6294"]),    # multi-account position (aggregated)
  _acctColor: "#4f46e5",                   # display color for lead account
  is_animating: true,                      # SSE live (false = snapshot)
  price_source: "live",                    # live|snapshot_settled|snapshot_unsettled
}
```

**Market-open gate** — LTP depends on `isMarketOpen()`; day P&L is purely poll-driven (§1)
with no live-SSE-tick dependency at all:
- Open: live SSE tick + broker poll LTP used for display; day P&L via `baseDayPnlForPosition()`
  (the sole Day P&L formula — `livePositionDayPnl` and its live-tick delta term were removed)
- Closed: `daily_book` snapshot LTP + zero day P&L (no intraday MTM)

**Throttle** — 4 Hz (250ms, `_LTP_PAINT_MS` constant in MarketPulse.svelte); SSE ticks can 
fire 100/sec under load but are throttled to one paint per 250ms minimum

### 11.1 Position Day P&L SSOT (`positionsDayPnlStore`)

Module-level singleton in `frontend/src/lib/data/positionsDayPnlStore.svelte.js` is a 
backward-compat shim that delegates to `portfolioStore.svelte.js`. It exports `{ total, 
byKey }` where:
- `total` — sum of all position day P&L (₹ value, real-time)
- `byKey` — symbol-to-day_pnl map, keyed by plain uppercase tradingsymbol (no exchange prefix)
- `setFromPulse()` — no-op as of 2026-09 (Pulse no longer overrides store)

**Underlying SSOT**: Computation has moved to `portfolioStore.svelte.js`, which consolidates 
positions, holdings, and funds into one reactive computation via `$derived.by()`. The shim 
provides backward compatibility for existing consumers.

**Consumers**:
- **PositionStrip P pill** (nav): reads `store.total` for hero nav badge
- **Dashboard hero** (if applicable): reads `store.total` for quick-scan P&L
- **MarketPulse positions grid TOTAL row**: reads from store for pinned-row aggregation

**Rationale**: Unified backend consolidation eliminates race conditions where separate 
stores went null during poll refresh cycles, causing derived values to zero out.

### 11.2 Holdings Day P&L SSOT (`holdingsDayPnlStore`)

Module-level singleton in `frontend/src/lib/data/holdingsDayPnlStore.svelte.js` is a 
backward-compat shim that delegates to `portfolioStore.svelte.js`. It exports `{ total, 
byKey, byAccount, chgPctByKey }` where:
- `total` — sum of all holdings day P&L (₹ value, real-time)
- `byKey` — symbol-to-day_pnl map, keyed by plain uppercase tradingsymbol
- `byAccount` — per-account holdings day P&L breakdown + `'TOTAL'` for pulse-scope aggregate
- `chgPctByKey` — symbol-to-day_pnl_percent map

**Underlying SSOT**: Computation has moved to `portfolioStore.svelte.js` (same unified 
store as §11.1 positions). The shim provides backward compatibility for existing consumers.

**Consumers**:
- **PositionStrip H pill** (nav): reads `store.byAccount['TOTAL']` for hero nav badge
- **Dashboard hero** (if applicable): reads `store.total` + `store.byAccount` for summary cards
- **Pulse Holdings grid TOTAL row**: uses same store for consistency
- **NavStrip holdings display**: reads store directly

**Rationale**: Holdings day P&L previously stale when broker reset to 0 at settlement. 
Unified store consolidation ensures consistent values across NavStrip, Dashboard, and Pulse 
throughout closed-hours window.

---

### 11.3 Single Arbitrated Source per Field — Chg% Denominator and Anchor Rows (2026-10-20)

Rows that display fields expected to move together (`ltp`, `close`, `change_pct`, `day_pnl`)
take each field from exactly one arbitrated primary source. Secondary channels are fallback-only.
Commits `9a983ca5` (Chg% denominator) and `8d6be90e` (anchor consolidation).

- **Day P&L % denominator** (`_prev_market_value`): the backend `prev_close` only. Each position and
  holding leg accumulates `prev_close × |qty|` into `_prevCloseSsot` / `_prevCloseHoldSsot`
  (`frontend/src/lib/data/pulseUnified.js`, the position and holding merge loops). `finalizeRows()`
  sums the two. The denominator never reads `row.close`, which is live-quote-sourced and serves
  bid/ask/depth display.
- **Blank-vs-zero**: when no leg carries a prior settlement (a position opened today), the
  denominator falls back to cost basis (`|avg × qty|`), mirroring the backend `day_change_percentage`
  fallback. The fallback sits at accumulator level, not inside `dayChangePct()`. The value is then
  day P&L ÷ cost, a different meaning from day P&L ÷ prior market value.
- **Underlying-anchor rows**: `mergeUnderlyingAnchors()` calls the shared `_applyQuoteFields(row, snap,
  q)` at both sites. The `snap` argument is the symbolStore copy keyed by the anchor's resolved
  tradingsymbol. The bespoke fill-only-if-null `_applyUnderlyingQuoteFields` is deleted.
- **Two columns are both headed "Chg %"**: the left grid `change_pct` column is the raw symbol
  day-change with no quantity weighting, live-quote-sourced by design (see §14 Column Definitions).
  The right-grid `day_pnl_pct` column is Day P&L ÷ prev market value and is the column this change
  affects. Operators comparing the two should expect them to differ.
- Movers keep their own backend poller and are not consolidated. Anchor rows (`_isUnderlyingAnchor`)
  suppress the `chg-up`/`chg-down` direction classes and show the `sym-anchor-bar` marker
  (`frontend/src/lib/data/pulseColumns.js`, lines 151-158 and 173-176).

Tests: `frontend/src/lib/__tests__/data/pulseUnified.test.js` (accumulator and zero-denominator
cases), `frontend/src/lib/__tests__/data/nav.test.js` (`dayChangePct`).

---

## 12. Grid Buckets — Left Column

Three distinct left-panel grids (Pinned, Watchlist, Movers Winners/Losers) share the same 
column definitions but render different row subsets filtered from `unifiedRows`.

**Pinned grid** (`gridPinned`):
- Rows: `_majorGroup === 'pinned'` (operator-curated 23-symbol default for demo)
- Tab: always shown; cannot be hidden or toggled off
- Add/remove: pencil button (admin/designated only) opens inline editor
- Watchlist-item link persisted to DB for future pin-set customization

**Watchlist tabs** (dynamic):
- One tab per activated watchlist + the "Pinned" pinned-list tab
- Rows: symbols in the currently-active watchlist list (selected via tab click)
- Show/hide: controlled via unified "Show" MultiSelect (`selectedShow` array)
- Add symbol: inline SymbolSearchInput + type-picker → `addWatchlistItem()` → `activeListsStore` refresh
- Remove: row × button (left-click to remove); confirmation guard for delete-list operations
- Reorder: drag-and-drop or up/down buttons persisted to `watchlist_items.display_order`

**Movers grid** (Winners / Losers tabs):
- Rows: `_majorGroup === 'movers'` filtered by `_moverDirection === 'winners'` or `'losers'`
- Source: `/api/watchlist/movers` endpoint; 30s TTL during open hours; persisted snapshot during closed
- Headers show "Last updated: <time>" when `moversSnapshotAt` is non-null (closed-hours snapshot)
- Sticky flag: some movers kept visible across refreshes (operator-marked in backend)
- Segment-aware: NSE open → NSE equity movers; NSE closed + MCX open → MCX movers; both closed → NSE snapshot

**Movers gate** (market-segment-aware):
- State S1 (both open): NSE equity movers displayed
- State S2 (MCX only): MCX commodity movers displayed
- State S3 (both closed): NSE movers snapshot (from last S1 close)
- State S4 (pre-open): NSE snapshot (from prior day)

All left-grid columns use `mkLeftColDefs()`:
- Symbol (168px, pinned left) — MCX/CDS virtual label (CRUDEOIL not CRUDEOIL26JUNFUT)
- 5d sparkline (44px) — mini SVG price curve; blank if broker rate-limited
- LTP (77px) — live SSE + tick-flash; snapshot frozen during closed hours
- Chg % (64px) — raw symbol change % (no qty weighting); directional (green/red)
- Close (68px) — previous session EOD price (muted)
- Open (68px) — today's opening price (muted)
- Volume (58px) — intraday volume; compacted format (e.g. "45.6M")
- OI (58px) — open interest for F&O; compacted

---

## 13. Grid Buckets — Right Column

Two distinct right-panel grids (Positions, Holdings) show live account positions and holdings 
with account-scoped filters and a pinned TOTAL row at bottom.

**Positions grid** (`gridPositions`):
- Rows: `_majorGroup === 'positions'` + `_includesPosAcct(account)` filter
- Live: broker + SSE delta during market hours; `daily_book` snapshot when closed
- Account filter: MultiSelect on `positionsAccounts` (empty = all); persisted to sessionStorage
- TOTAL row: pinned bottom, shows sum of filtered positions + live F&O-only expiry value
- Columns: St · Symbol (account tint) · 5d · LTP · Chg % · Lots · Model · Qty · O/N Qty · Avg · Close · Day P&L · P&L · P&L % · Exp P&L · Extrinsic · Capt % · Open · Vol · OI · Account (exact order in §13)

**Holdings grid** (`gridHoldings`):
- Rows: `_majorGroup === 'holdings'` + `_includesHoldAcct(account)` filter
- Source: broker holdings + daily_book snapshot; LTP never intraday-split
- Account filter: separate MultiSelect on `holdingsAccounts`; persisted independently
- TOTAL row: sum of filtered holdings (cost basis + current value)
- Columns: Symbol (account tint) · 5d · LTP · Chg % · Qty · O/N Qty · Avg · Close · Day P&L · P&L · P&L % · P&L/sh · Lots (immediately before Invested) · Invested · Value · Open · Vol · OI · Account (exact order in §13) — Model and Capt % are F&O-only and are excluded (2026-12-03)
- **Note**: St (pos_state) column is filtered out of holdings grid; only visible in positions grid

**Right-grid column order** (via `mkRightColDefs()`):

Positions grid (`mkRightColDefs()` minus `pnl_per_share`, `inv_val`, `cur_val` — the
`positionsColDefs` filter in `MarketPulse.svelte`):
- Symbol (168px, pinned) — account-tinted background (color per lead account)
- **St** (30px) — pos_state indicator; displays '○' for all position rows with `quantity` defined;
  fallback rendering for unenriched rows. Not shown in holdings grid.
- 5d sparkline (44px)
- LTP (77px) — SSE tick + vs-avg/vs-prev heat; snapshot-frozen when is_animating=false
- Chg % (64px) — `day_pnl_pct`: Day P&L ÷ prior market value (close × qty); tick-flash on poll change
- **Lots** (52px, immediately after Chg %) — qty in F&O lot units via `lotsForRow()`; null hidden
- **Model** (68px, 2026-12-03) — `PositionRow.model_price`, the raw per-unit model-derived price;
  options and futures only. Null renders the grid's null placeholder, never 0. See §17.10.
- Qty (56px) — net qty, aggregated across accounts; null hidden. A flat closed F&O leg shows its
  entry size (§17.10).
- O/N Qty (62px) — overnight qty carried from the prior session; positions only
- Avg (68px) — weighted average entry (directional tint: long green, short red, flat gray)
- Close (muted) — previous close
- Day P&L (58px) — today's profit/loss; tick-flash on poll cycles (300ms); pinned TOTAL row reads from `positionsDayPnlStore.total` (commit 27a8e442), regular rows read from `positionsDerivedStore.byKey[sym].day_pnl` (5s cadence)
- P&L (58px) — lifetime profit/loss; directional + tick-flash
- P&L % (64px) — P&L as % of cost basis
- **Exp P&L** (78px, F&O only, new) — expected P&L at expiry for open option legs; reads from `positionsDerivedStore.byKey[sym].exp_pnl` (5s cadence); blank for holdings/equity rows
- **Extrinsic** (78px, F&O only, new) — time value remaining: `exp_pnl - (ltp - avg) × qty`; zero for closed legs, zero for FUT/equity; blank for holdings rows
- **Capt %** (F&O only) — lifetime P&L as a % of theoretical Exp P&L; null-guarded near zero
- Open · Vol · OI — caller-supplied columns, appended after Capt %
- Account (86px) — lead account + "+N" for multi-account rows; STALE@HH:MM badge on circuit-breaker rows

**Account column (trailing) styling in MarketPulse** (Sep 2026, commit 7ccb2e50):
The account column in the positions/holdings grids now renders with a 3px left-border 
stripe (CSS class `ag-col-acct` + injected `--acct-stripe` CSS property) instead of 
text color. This canonical treatment matches the PerformancePage styling and provides 
visual distinction between account grouping and data values.

Holdings grid (`mkRightColDefs()` minus `pos_state`, `exp_pnl`, `extrinsic`, `capt_pct`,
`model_price`; `Lots` moved to sit immediately before Invested — the `holdingsColDefs` builder in
`MarketPulse.svelte`):
- Symbol (168px, pinned) — account-tinted background
- 5d sparkline (44px)
- LTP (77px)
- Chg % (64px)
- Qty (56px)
- O/N Qty — always blank on holdings (positions only)
- Avg (68px)
- Close (muted)
- Day P&L (58px)
- P&L (58px)
- P&L % (64px)
- P&L/sh (78px) — holdings only (`pnl_per_share`, filtered out of the Positions grid)
- **Lots** (52px, immediately before Invested) — qty in F&O lot units; via `lotsForRow()` helper.
  Positioned immediately before Invested column for better UX flow (contract quantity → invested basis).
- Invested (78px) — cost basis (avg × held qty)
- Value (78px) — current value (LTP × held qty)
- Open · Vol · OI — caller-supplied columns
- Account (86px)

**Day P&L recompute** — reads from `positionsDerivedStore.byKey[sym].day_pnl` (5s cadence):
- Store computes via `baseDayPnlForPosition()` on every 5s book-poll cycle + immediate on postback
  fill (WebSocket order_update triggers cache invalidation) — purely poll-driven (§1), no live-tick
  delta term (`livePositionDayPnl` was removed entirely, not just for the closed-market branch)
- `baseDayPnlForPosition(row)`: broker day_change_val, or lifetime pnl if missing, open or closed
- **No Pulse override**: Replaces legacy `setFromPulse()` mechanism; all consumers read the store's computed value directly instead of Pulse-written values
- **Derivatives candidates**: Per-root day P&L sums in overlay converge to Pulse positions TOTAL by reading `positionsDerivedStore.byKey[sym]` (F&O/equity positions) and `holdingsDayPnlStore.byKey[sym]` (equity holdings). `_dayPnlForLeg` helper retained for `_legExpPnlDisplay`, flash updates, and per-root aggregation.

**TOTAL row** (pinned bottom):
- Positions: sums all filtered position rows; day P&L valueGetter reads `positionsDayPnlStore.total` for pinned rows (detection: `p.node?.rowPinned && p.data?._majorGroup === 'positions'`), ensuring TOTAL reflects accurate store-aggregated day P&L; F&O-only expiry value appended to P pill slot 3
- Holdings: sums all filtered holdings; day P&L = `p.data?.day_pnl` (accumulated holdings total)
- Styling: amber background (22% opacity) + borders to distinguish from data rows
- P&L %-cell formula: `day_pnl / (close × qty)` per symbol, market-value-weighted for TOTAL

### 13.1 Derivatives Snapshot Grid Reactive Chain (Sep 2026, commit 91cccd02)

The derivatives page (`/admin/derivatives`) Snapshot grid and payoff chart received 
reactive-chain fixes to eliminate data-sync gaps during symbol switches, market-open/close 
transitions, and hibernation exit. Eight improvements ensure consistent per-row Snapshot P&L, 
payoff chart spot-price, and TOTAL row convergence with NavStrip.

**REACTIVE-CHAIN BUG FIXES**:

**Gap A — Symbol switch stale stub** (fix: capture `selectedUnderlying` before `untrack()`):
- `_clientPayoffStub` derived was reading `selectedUnderlying` INSIDE `untrack()`, so symbol 
  switches from user-click never reached the derived. When operator changed underlying via 
  picker, old payoff curve remained visible until next SSE tick or manual refresh.
- Fix: derive captures `const _sel = selectedUnderlying` BEFORE calling `untrack()`, then 
  uses `_sel` inside the untracked closure. Now symbol switch triggers immediate payoff 
  chart re-render.

**Gap B — Market-close quote stall** (fix: always track `_quoteGeneration`, never gate it):
- `liveSpot` and `_clientPayoffStub` previously gated the counter via 
  `if (!isMarketOpen()) void _quoteGeneration`, dropping quote-generation count from 
  dependency set during market hours. Batchquote completions then failed to re-trigger 
  spot price or payoff stub re-derivation.
- Fix: unconditionally `void _quoteGeneration` in both deriveds (outside the `if` gate). 
  Now every batchQuote completion always triggers payoff chart re-render, even during 
  closed hours when SSE ticks are frozen.

**legs-driven loadStrategy effect (fix: fire after legs updated, not before)**:
- `loadStrategy()` on symbol switch previously fired BEFORE `legs` were re-written (Svelte 5 
  effect declaration order), so strategy fetch used stale legs from the old underlying. 
  Users would see the old strategy briefly displayed.
- Fix: added new `$effect` that fires AFTER legs-update effect (declared later in file) 
  with guard `if (stratUnd && stratUnd === sel.toUpperCase()) return` to skip when strategy 
  already matches. Now symbol switch: legs update → strategy refetch → both visible in sync.

**Strategy wipe guard on hibernation** (fix: check `_positionsRefreshedAt` freshness):
- On page show (hibernation exit), `loadStrategy()` could fire before `loadPositions()` 
  completed, using qty=0 legs → strategy wiped (set to null). Users returned to page and 
  saw strategy erased.
- Fix: added `_positionsRefreshedAt` timestamp (set after each successful `loadPositions()`). 
  Strategy wipe guard now checks `_positionsFresh = _positionsRefreshedAt > 0 && 
  (Date.now() - _positionsRefreshedAt < 30_000)` before clearing. Only wipes if positions 
  are stale (>30s old) or never loaded.

**DATA-SYNC IMPROVEMENTS**:

**Per-row Snapshot P&L (5s update latency)**:
1. A `$effect` watches `positionsStore.value` and re-runs the F&O position transformation 
   whenever positions load (at page mount or on 5s book-poller). Sim rows preserved. 
   Per-row Snapshot P&L and Exp P&L values update within 5 seconds of the broker's 
   book cycle — no fill event required.

**Payoff chart spot price (always-on off-market refresh)**:
2. A `_quoteGeneration` counter (`$state(0)`) is incremented in `loadUnderlyingQuotes()` 
   after `_underlyingQuotes = next`. Both `liveSpot` and `_clientPayoffStub` track the 
   counter unconditionally, ensuring the payoff chart's spot price re-derives after each 
   quote refresh even when SSE ticks are frozen (off-market window).
3. `loadUnderlyingQuotes()` interval changed from `marketAwareInterval` (pauses off-market) 
   to `visibleInterval` with throttle `'throttle:30000'` (5s when visible, 30s when hidden). 
   Off-market spot prices are now fetched continuously, needed for payoff curve positioning 
   and EV calculations during closed-hours.
4. `loadUnderlyingQuotes()` is called fire-and-forget at the end of `loadPositions()` 
   (not waiting for interval tick), ensuring underlying quotes are available immediately 
   when positions first load.

**Cold-start strategy preservation**:
5. The `strategy = null` clear branch now requires `_positionsLoaded && instrumentsReady` 
   before proceeding, preventing a race where a sessionStorage-cached strategy was wiped 
   before positions and instruments finished loading.

**TOTAL row NavStrip parity**:
6. `_snapshotTotalDay` rewritten to use `livePositionDayPnl()` with live LTP sourced from 
   `getSnapshot(sym)?.ltp` at 4 Hz (250ms throttle via `_LTP_PAINT_MS`). The Snapshot grid 
   TOTAL row now matches NavStrip P1 exactly when no equity intraday positions exist. 
   *(Superseded — §1 poll-only redesign, round 4: `livePositionDayPnl` was removed entirely; 
   positions Day P&L is purely poll-driven via `baseDayPnlForPosition`, no live-SSE-tick 
   delta term. See §13.3 for the current per-row-sum TOTAL formula.)*

**CandidateLegRow LTP reactivity**:
7. LTP in CandidateLegRow now reads `getSnapshot(sym)?.ltp` first (SSE-reactive at 4Hz), 
   falling back to `legAnalytics.ltp` then `c.ltp` (broker API). Leg rows show live ticks 
   immediately from the symbol store rather than waiting for broker polling cycles.

**TOTAL row label clarity**:
8. Added `title="Includes all positions (equity intraday + F&O)"` tooltip to the TOTAL 
   row label, clarifying why the total may exceed the sum of per-underlying sub-rows 
   (equity intraday positions are not grouped by underlying).

**Impact**: All per-row Snapshot data refreshes within 5 seconds of the broker's book 
poller cycle. Payoff chart spot price and day-P&L TOTAL remain synchronized across the 
derivatives page, MarketPulse grids, and NavStrip throughout symbol switches, market-open 
and closed-hours windows, and hibernation transitions.

**Per-leg Day P&L rescue path (Sep 2026)** — unified store approach:
- Per-leg Day P&L in the Candidate Legs grid reads from `positionsDerivedStore.byKey[tradingsymbol]` 
  (canonical source shared with NavStrip P:1), then falls back to `baseDayPnlForPosition(c)`.
- **Store-driven refresh**: `positionsDerivedStore` is populated on every 5s book-poll and immediate 
  postback fill, ensuring Candidate Legs display matches NavStrip hero badge and Pulse grid cells 
  without any Pulse-page-dependency or stale-override side effects.
- **MCX settlement stability**: After MCX settlement reset at 23:30 IST, store retains computed day P&L 
  across the settlement window even when broker REST poll returns `day_change_val=0`. Leg rows see correct 
  non-zero Day P&L matching NavStrip F&O pill (P1) and positions grid TOTAL row.
- **Fallback**: If the symbol is not in the store (e.g., closed-out holdings or non-position legs), 
  calculation reverts to `baseDayPnlForPosition(c)` (broker `day_change_val` or lifetime `pnl`).

### 13.2 Underlying Picker Auto-Select Active-Qty Underlying (One-Time Promote)

The derivatives page underlying picker now auto-promotes from a watchlist/pinned provisional 
selection to the first active-position-tier underlying on cold load.

**Picker tiers architecture**:
- **Tier 1** (options): option positions keyed by root
- **Tier 2** (futures): futures positions keyed by root
- **Tiers 3–6** (watchlist, indices, commodities, etc.): provisional/informational roots
- **qtySum field**: All six tiers now carry a `qtySum` field
  - Tier 1 & 2: actual position qty (sum of all contracts for that root)
  - Tiers 3–6: 0 (no active position)

**Auto-select behaviour** (one-time, gated by `_autoSelectDone` flag):
- Fires once when `_positionsLoaded` first becomes true
- Condition: current selection has `qtySum = 0` AND a position-tier option (Tier 1 or 2) 
  with `qtySum > 0` exists
- Action: auto-promotes to the first active underlying (highest `qtySum`)
- After promotion: `_autoSelectDone = true` → subsequent 5s position refreshes do NOT 
  re-promote, allowing operator to manually select an inactive underlying if desired

**Initial picker selection** (when page mounts with no prior session selection):
- Now prefers `firstActive` (first option with `qtySum > 0`) over `opts[0]`
- Ensures operators land on a position-tier root rather than a random watchlist symbol

**Rationale**: Operators frequently return to positions they hold. Auto-promoting to the 
first active-qty underlying on cold load reduces one-click navigation and surfaces the 
operator's most material positions immediately.

---

### 13.3 Snapshot TOTAL Day P&L — Sum of Per-Underlying Rows

The Snapshot grid TOTAL row day P&L now computes as the sum of per-row day P&L values 
via `Object.values(_dayPnlByRootMap)` instead of applying `livePositionDayPnl` to raw 
`positionsStore.value` rows. *(`livePositionDayPnl` referenced here is historical — it
was removed entirely in the §1 poll-only redesign, round 4; the per-row values summed
into the TOTAL now come from `baseDayPnlForPosition` via `_byUnderlyingTotals`'
`day_without`/`day_with` fields, sourced from `rollupByUnderlying` in
`derivativesMath.js` — same "sum of rows" principle this section documents, current
plumbing differs from the `_dayPnlByRootMap` name below.)*

**Problem fixed**:
- Prior formula applied `livePositionDayPnl` to broker-stamped positions, which included 
  `prev_settlement_pnl` field. This caused `baseDayPnlForPosition` to diverge from 
  `(pollLtp - prev_close) × qty`, creating large day P&L divergence (up to ±54k on 
  MCX futures positions).
- Example: a MCX FUT with `prev_settlement_pnl = 10000` and `(ltp - close) × qty = 500` 
  would show TOTAL = 10000 instead of 500.

**New formula**:
- `_snapshotTotalDay = Object.values(_dayPnlByRootMap).reduce((a, b) => a + b, 0)`
- Each entry in `_dayPnlByRootMap` is the canonical day P&L for that root (computed via 
  `livePositionDayPnl` for live positions or `_dayPnlForLeg` for option legs)
- Symmetric with `_snapshotTotalPnl` and `_snapshotTotalExp` — TOTAL = sum of per-rows 
  by construction

**Impact**: Snapshot grid TOTAL day P&L now matches the sum of visible per-row day P&L 
cells, eliminating ±54k divergence on MCX positions and ensuring visual consistency with 
the grid.

---

### 13.4 MCX Underlying Spot Resolution — Virtual Roots to Front-Month Contracts

The derivatives page (`/admin/derivatives`) Snapshot grid and underlying picker now resolve
MCX synthetic roots (e.g. "CRUDEOIL") to actual front-month contracts (e.g. 
"CRUDEOIL26OCTFUT") before sending to `batchQuote` and subscribing to KiteTicker.

**Problem fixed**:
- `_underlyingQuoteKeys` derived previously always sent the raw root symbol to `batchQuote`,
  causing two failures: (a) KiteTicker never subscribed (synthetic roots have no real 
  instrument token), and (b) `loadUnderlyingSpots` received no SSE updates for synthetic 
  roots, causing `liveSpot` to freeze at page-load analytics value instead of ticking live.
- Result: operators viewed stale MCX spot prices (analytics ETD or daily_book snapshot) 
  instead of real-time SSE ticks throughout the MCX trading day.

**Implementation**:
- `_underlyingQuoteKeys` now reads `instrumentsReady` (front-end instrument cache ready flag)
- For each underlying in `selectedRoots` or picker tiers, calls `findNearestFuture(root)` to 
  resolve the synthetic root → nearest expiry contract key (e.g. "CRUDEOIL" → "CRUDEOIL26OCTFUT")
- Resolved contract keys sent to `loadUnderlyingQuotes()` via `batchQuote`
- Backend `batch_quote()` handler now also uses the resolved broker key for `seen_pairs` in 
  `_subscribe_batch_universe_to_ticker`, triggering real-time KiteTicker subscriptions
- `_lastQuoteSig` (subscription cache hash) now includes `quoteKey` in addition to root symbol, 
  ensuring a front-month rollover (same root, new contract tradingsymbol) triggers immediate 
  re-subscription and payoff chart re-render

**Impact**: MCX active-underlying spot prices now update live via SSE ticks throughout the
trading day. Derivatives page spot-price display, payoff chart positioning, and EV 
calculations reflect real-time MCX rates instead of freezing at page-load or settlement. 
Front-month futures rollovers are detected and resolved automatically without manual refresh.

---

### 13.5 Derivatives Page Fill Reflection and Leg Coherence (Oct 2026)

The derivatives page Snapshot and Candidate Legs grids now reflect fills optimistically and
maintain coherence between live-tick LTP and poll-driven leg quantities, eliminating delays
and stale price displays.

**Optimistic fill application**:
- Previously, `position_filled` WS events only extracted `order_id` and `fill_price` for
  toast-matching; the page forced a full `fetch_positions()` refetch before reflecting the
  fill in grids. Operators waited 5+ seconds for round-trip confirmation.
- Fix: Fills are now applied optimistically to affected legs immediately from the WS
  payload. `provisionalPositions.svelte.js` exposes `applyFill()`, `clearFill()`, and
  `clearAll()` which insert/update the position locally. A 60-second safety timeout
  (`clearFill` callback) auto-reverts the provisional state if a later poll never confirms
  it. File: `+page.svelte` uses `_provisionalForCandidates` derived to suppress duplicate
  display when a real poll-confirmed row exists for the same (symbol, account).

**Leg price–quantity coherence**:
- Per-leg LTP ticks live via WebSocket (1s+ refresh) while leg quantity and average cost
  come from REST polls (5s cadence). Previously, a leg shown with quantity=10 could display
  a live LTP even after the position was fully closed, or show quantity=0 with an active
  price feed.
- Fixes in `CandidateLegRow.svelte`: (a) once `qty` reaches zero, the live price feed
  freezes — row stays visible with a CLOSED tag and realised P&L, but LTP no longer ticks;
  (b) a newly-added provisional leg with no real tick yet renders P&L as "—" instead of
  misleading 0.00.

**Payoff chart overlay refresh indicator**:
- The rotating-circle loading spinner previously fired on every `loadStrategy()` call,
  firing continuously during routine 5s refresh cycles. It obscured the chart body.
- Fix: Spinner is now reserved for first-load / empty-state only. Routine refresh cycles
  instead flash the LTP/CHG% stat-row values using the existing live-tick flash mechanism
  (the same one used elsewhere in Pulse for real-time data flicks). File: `+page.svelte`'s
  `loadStrategy()` — `_stratRefreshing` only sets `true` inside the genuine first-load branch.

**Impact**: Fills appear in Snapshot and Legs grids within 1–2 seconds of WSdispatch,
eliminating the prior 5+ second wait. Closed legs stop showing live ticks. Routine chart
refreshes use a lighter visual indicator, keeping the payoff curve unobstructed.

---

### 13.9 Column Width Reductions Across All Pulse Grids (Sep 2026)

Pulse column widths were optimized to reduce horizontal scrolling burden on mobile and 
narrow desktop viewports. Changes ship uniformly across all grids (Positions, Holdings, 
Pinned, Watchlist, Winners, Losers, Derivatives Legs, Derivatives Snapshot):

**Numeric column widths** (all Pulse grids):
- **Day P&L**: 78px → 58px (min 45px, max 72px) — tighter vertical stripe
- **P&L**: 78px → 58px (min 45px, max 72px) — matches day P&L width
- **Exp P&L** (derivatives legs only): 90px → 68px — compact notation
- **Extrinsic** (derivatives legs only): 90px → 68px — time-value stripe

**CSS Grid columns** (derivatives legs grid `.cand-grid`):
- **St** (position state column): 38px → 28px — minimal room for circle glyph

**Rationale**: Numeric values in Pulse grids use ultra-compact formatting 
(`aggCompact` notation: L/K/C for large values, decimals for small). Reduced 
column space encourages compact display on mobile and aligns wide-screen 
padding with operator scrolling expectations (sidebar pinned, grid scrollable).

---

## 14. Column Definitions

Every ag-Grid column uses a factory function (e.g. `mkLtpCol`, `mkPrevCol`) that accepts 
accessor functions for reactive state. Factories are called once at grid mount; closures capture 
the accessors so cells see current $state values on every redraw (not stale bindings).

**Value formatters** (pure, no leading +, no ₹ prefix, right-aligned for numerics):
- `numFmt`: price-precision format (2 decimals); null → "—"
- `aggFmtGrid`: compact format for large numbers (45.6M, 150K); null → "—"
- `aggCompact`: ultra-compact notation for large P&L values (L/K/C: <1K decimal,
  <100K K, <10M L, ≥10M C). Used for Exp P&L and Extrinsic columns; null → "—"
- `pctFmtGrid`: percentage with % suffix (12.45%); null → "—"
- `qtyFmt`: quantity format (no decimals for whole shares); null → "—"
- `fmtLots`: lot format (F&O contract units); null → "—"

**Cell classes** (CSS for color + tick-flash):
- `dirCls(value)` → `"cell-pos"` (v > 0 green), `"cell-neg"` (v < 0 red), `"cell-flat"` (v = 0 gray)
- `mkPnlCellClass()` → base + directional color class only (`dirCls`). P&L columns do not
  flash; the cascade and poll-diff flash logic that once lived here has been removed
- `mp-pnl-cell` — background tint (light green/red 10%)
- `tf-up`, `tf-down` — directional background pulse on the LTP column only (see §16)
- `ltp-vs-avg-up/down/flat` — heat encoding LTP vs entry average
- `ltp-vs-prev-up/down/flat` — heat encoding LTP vs previous close
- `ltp-snap` — static styling (no animation) when is_animating=false
- `ltp-snap-unsettled` — dashed border for pre-settled snapshot rows

**LTP dual-signal color system** (Sep 2026):
- **Persistent text color** — reflects LTP change vs `prev_close` direction at page load;
  remains stable unless broker poll updates the `change_pct` field.
  - Green (positive): LTP > prev_close
  - Red (negative): LTP < prev_close
  - Muted gray (no change or zero close)
- **Background flash** (`.tf-up` / `.tf-down`) — LTP column only. Fires on the real tick
  direction (up/down) when an SSE tick or a poll-cycle LTP change moves the value, via the
  shared tick-flash helper (`createTickFlash()` / `tickBus`). Suppressed when LTP doesn't
  change between ticks (zero-guard on delta detection).
- Dual signals provide immediate visual feedback: background flash for moment-to-moment
  price movement (tight 4Hz cadence), persistent text color for intraday directional
  trend (updated on 5–30s broker poll cycle).
- Legs grid `CandidateLegRow` LTP value text applies `cell-pos` / `cell-neg` / `cell-flat`
  CSS class based on LTP vs `prev_close` direction. Snapshot card Spot LTP in 
  `+page.svelte` receives the same directional text color treatment.
- Rationale: dual signals reduce noise (no flash on unchanged ticks) while providing
  both momentum feedback (flash) and trend persistence (text color); text color provides
  higher contrast than box-shadow bars; aligns with cell-value styling across all grids.

**LTP cell resolution** (via `mkResolveCellLtp()`):
- Priority: live SSE snapshot (`snap[sym]` when > 0) > polled ltp field > null
- MCX commodity special case: check `quote_symbol` first (resolved contract key) before raw symbol
- Returns null (renders "—") when no positive price available
- Poll-time LTP has `ltp_ts=0` so SSE ticks always win despite later poll completion time
- Hover tooltip: `tooltipValueGetter` on `mkLtpCol` returns `"No live price"` when LTP is null, 
  applied to all grids (MarketPulse left/right panels, Snapshot grid, Derivatives Legs grid)

**Lot display** (F&O only):
- `lotsForRow(row)` (`frontend/src/lib/data/lotsForRow.js`) → lot count for CE/PE/FUT: `row.lots`
  when present, else qty ÷ lot size. Equity holdings on an F&O underlying use the underlying lot.
  Other rows read 0; null only for TOTAL rows. Closed F&O legs: see §17.10
- Underlying holdings on F&O underlyings use the underlying lot size (not contract)
- `fmtLots()` formats cleanly (e.g. "2.5" for 2.5 lots) or "—" when null

**CE/PE text color** (Sensibull convention):
- Green for CE (call, bullish), Red for PE (put, bearish) when visible in symbol display
- Implemented in symbol cell renderer via `mkSymColRight` / `mkSymColLeft`

**Direction border indicator** (extended to all grids, Sep 2026):
The right-edge colored border on the symbol column now appears consistently across 
ALL Pulse grids to signal position direction (long/bullish vs short/bearish):

- **Positions & Holdings** (existing behavior, commit 307a8c5a):
  - Row class: `pos-long` (green border) or `pos-short` (red border)
  - Selector: `ag-col-sym::after` pseudo-element
  - Indicates position type: long, short, or direction inferred from average price sign

- **Pinned, Watchlist, Winners, Losers** (Sep 2026, commit 7ccb2e50):
  - Cell class: `chg-up` (green border) or `chg-down` (red border) on symbol cell via 
    `cellClassRules: { chg-up, chg-down }` driven by `change_pct`
  - Selector: `ag-col-sym-left::after` pseudo-element with 2px right-edge direction bar
  - Indicates intraday direction: price change up (green) or down (red) since previous close
  - Plain `ag-col-sym-left` now has `position: relative` in app.css to enable pseudo-element positioning

- **Derivatives Legs** (existing behavior, unchanged):
  - Row class: `cand-sym-acct` on the symbol cell
  - Selector: `cand-sym-acct::after` pseudo-element (border maintained from existing CSS)
  - Indicates leg direction (long/short derived from order side)

- **Derivatives Snapshot (by-underlying)** (new, commit 307a8c5a):
  - Row class: `byund-dir-long` (green) or `byund-dir-short` (red)
  - Selector: `byund-und::after` pseudo-element
  - Indicates net direction across all legs for that underlying

**Visual consistency**: All four direction-indicator pseudo-elements use the 
canonical `--algo-green` and `--algo-red` tokens from `:root`, ensuring 
uniform color across all surfaces. Border width and positioning tuned 
per-grid layout (ag-Grid vs CSS Grid, fixed vs flex columns).

**Chg% right-border separator** (Sep 2026, commit 6310d70f):
The `change_pct` (Chg%) column now carries an inset right-border CSS class 
on all grids, marking the division between market-data columns and P&L 
columns:

- **Left grids** (Pinned, Watchlist, Winners, Losers): CSS class `chg-right-sep` 
  on the `left_change_pct` column cell. Creates an inset right-border (subtle 
  visual separator, 1–2px, canonical `--algo-dim` token).
- **Holdings grid** (right panel): `left_change_pct` cell carries `chg-right-sep` 
  class. When `qty_hold` is defined, `lots-left-sep` border applies on the Lots 
  column (existing behavior, unchanged).
- **Derivatives Snapshot grid** (by-underlying): CSS class `byund-chg-sep` 
  on the chg% span within each row. Inset right-border matches left/right grids.
- **Derivatives Legs grid** (candidate rows): new dedicated chg% column added 
  after LTP; displays computed change% = `(ltp − prev_close) / prev_close × 100`, 
  falls back to `c.change_pct`. CSS class `cand-chg-sep` on column header and cells.

**Rationale**: Separator marks the semantic boundary between "what the market did 
today" (LTP, Chg%, day%) and "what my portfolio did" (Day P&L, P&L, Exp P&L). 
Helps operators quickly scan grids by visual region.

**Position state (St) column and badge rendering** (Aug 2026, re-engineered 2026-10-16):

Priority order (highest wins): GTT > auto-paired > orphan > (none). The former "pinned" state
(manual `PIN{id}` pairs) was removed 2026-10-17 along with `PositionPinPicker.svelte`; the St
column has no click-to-pin action any more.
Shared badge logic: `frontend/src/lib/data/positionStateBadge.js:positionStateBadge(row)`.
Grid-specific cell renderers: ag-Grid `pulseColumns.js` (MarketPulse Positions), hand-rolled
`CandidateLegRow.svelte` (Derivatives Legs grid).

| State | Badge Glyph | CSS class | Tooltip | Action |
|---|---|---|---|---|
| **GTT** | "GTT" (text) | `badge-gtt` / `--algo-green-badge` | "Protected by a GTT stop-loss / target order." | (display only) |
| **Auto-paired** | `P1`, `P2`, etc. (group key) | `badge-paired` / `--algo-cyan-bg` | "Auto-paired P1 — detected automatically, may change on next poll." | (display only) |
| **Orphan** | "◇︎" (WHITE DIAMOND U+25C7 + text-presentation selector) | `badge-orphan` / `--algo-amber-bg` | "Unpaired position — no GTT, no auto-detected pair." | (display only) |
| **(none)** | "" (empty) | — | (not a position row: watchlist, mover, holding, TOTAL) | — |

**Rendering details**:
- St column displays glyph + color ONLY for position rows (`_majorGroup === 'positions'`); holdings, watchlist, movers, and TOTAL rows show no badge
- Column visible in Positions grid; hidden in Holdings grid (St column filtered out via `hide: true`)
- `positionStateBadge(row)` returns `{ state, glyph, color, bg, border, tooltip }` or `null` for non-position rows
- Defensive fallback: `null` state is rendered as empty (no glyph, no button) — callers never force a default glyph
- Derivatives Legs grid: checkbox renders before St cell for tab-order accessibility; St badge follows
- Column is visible in positions grid only; hidden in holdings grid
- **Info trigger (Oct 2026, commit f5aa9667)** — A separate small "i" info icon (distinct from the badge's own click-to-pin action) appears alongside the St badge in both MarketPulse's Positions grid and the Derivatives Legs grid. Clicking the info icon shows a tooltip with the per-state meaning (e.g., "Protected by a GTT…", "Auto-paired P1 — detected automatically…"), the same text already defined in `positionStateBadge.js:badge.tooltip`

**Lot-split display (Oct 2026, frontend-only)**:

A broker position whose quantity matches 2+ pair groups, or leaves an unmatched remainder, renders
as multiple display rows instead of one. Applies to the MarketPulse Positions grid and the
Derivatives Legs grid; `PerformancePage` is not wired (own badge logic, deliberately unchanged).

- **Trigger**: only multi-group or partial matches split. A row that cleanly matches one group with
  no leftover stays a single row; its St badge is still re-derived from the corrected pairing fields.
- **Pieces**: one row per matched group, labelled `P1`, `P2`, … ranked by matched quantity
  (largest first, symbol-pair tiebreak so labels stay stable across polls). Any leftover becomes an
  `Unmatched` row, which carries the orphan state.
- **Display signal**: a split piece is distinguished ONLY by the existing St-column badge
  (cyan `P1`/`P2`/… for a matched piece, amber orphan diamond for an `Unmatched` piece) — the same
  component already described above. An earlier revision of this feature also rendered a redundant
  cyan chip beside the symbol (`.badge-lotsplit` / `.cand-lotsplit-tag`); this was removed (2026-10)
  because it duplicated the St column and, for the `Unmatched` piece specifically, visually read as
  "paired" even though the St column correctly showed amber-orphan right next to it.
- **Quantity and amounts**: each piece carries its signed matched quantity. Amount fields (P&L,
  realised, unrealised, day P&L, prev settlement P&L, overnight qty, lots) are pro-rated by matched
  quantity with the last piece taking the exact remainder, so pieces sum to the original broker row.
  Account and total rollups therefore do not change.
- **Row identity**: pieces use the composite key `symbol::account::label`, so
  `mergePositionRows()` (`pulseUnified.js`) does not collapse them back into one row.
- **Scope**: `_isLotSplit` and `lot_piece_label` exist only at the display layer. The
  `/api/positions` response and its schema are unchanged. Flat rows (qty 0) always pass through.
- **Legs grid payoff-enable checkbox key fix (2026-10)**: the Derivatives Legs grid's own
  per-row "included in payoff" checkbox (distinct from the St badge) is keyed by
  `enKey(c) = account|symbol` in `+page.svelte`. Lot-split pieces of one broker row share
  that account+symbol, so toggling one piece's checkbox silently toggled every sibling piece
  too — reported as "selecting one row selects an additional row." Fixed by folding
  `lot_piece_label` into `enKey` (`account|symbol|lot_piece_label`); non-split rows are
  unaffected since `lot_piece_label` is empty for them. `CandidateLegRow.svelte`'s row `div`
  also now carries `data-lot-piece` for disambiguation (test hook).
- **St column header centering (2026-10)**: the St header label sat left-aligned while the
  body badge was already flex-centered. Fixed with a `.cand-state-hdr` rule (Legs grid,
  `+page.svelte`) and an `ag-header-cell-state` `headerClass` (MarketPulse Positions grid,
  `pulseColumns.js` + `app.css`), mirroring the existing `.ag-header-cell-spark` centering
  precedent.
- Full derivation rules and the backend gap it corrects: see §4.4 `pair_group_key` above.

**Per-account rows (2026-10-17, commit 8a59a17e; symbol-subtotal rows REMOVED 2026-10-17,
commit 2467151c)**:
- **One row per (account, symbol)**: the MarketPulse Positions grid no longer merges a symbol held
  in several accounts into one cross-account row. `mergePositionRows()` (`pulseUnified.js`) keys
  each position row `symbol::account` (lot-split pieces append `::label`). This matches the
  Derivatives Legs grid and `PerformancePage`, which already key by account + tradingsymbol.
- **Symbol-subtotal rows: removed.** Earlier, `buildPositionsDisplayRows()` (`pulseUnified.js`)
  inserted a `_isSubtotal` / `.mp-subtotal-row` summary row above a symbol held in 2+ accounts.
  Per operator ("the aggregate rows in positions should be removed"), that row is gone; the
  Positions grid shows only real per-account rows. Do not reintroduce aggregate rows without a
  new decision.
- **CE/PE-aware auto-pairing**: the lot-waterfall grouping key is now
  `(account, root_symbol, option_type)` in both `_auto_pair_positions()` (`positions.py`) and
  `splitPairedLots()` (`lotPairSplit.js`). CE pairs only with CE and PE only with PE, so a short PE
  can no longer falsely pair with a long CE of the same root and quantity. Futures and equity rows
  carry no option type and group as before.
- **Option type derivation**: `_option_type()` (`positions.py`) and `_optTypeFallback()`
  (`lotPairSplit.js`) require a digit before the `CE`/`PE` suffix. A plain `endswith` check would
  misread equity tickers such as `RELIANCE` or `BAJFINANCE` as call options.

**Numeric header style** — `numericHdr` CSS class for right-aligned headers matching data cells

---

## 14.5 Mobile Row Height Configuration

Pulse grids use responsive row heights configured at the ag-Grid JS level to eliminate 
CSS–JS mismatches on mobile (<720px viewport).

**Row height settings** (Sep 2026, commit 7ccb2e50):

| Grid | Desktop | Mobile (<720px) | Config location |
|---|---|---|---|
| MarketPulse (all six) | 28px | 36px | `pulseColumns.mkLeftColDefs()` + `mkRightColDefs()` → `rowHeight: _isMobile ? 36 : 28` |
| Dashboard mini-grids | 26px | 36px | `miniGrids.js` → per-grid rowHeight setting |
| NavBreakdown | 26px | 36px | `NavBreakdown.svelte` → grid config |

**Fix applied** (commit 7ccb2e50):
- Removed former CSS override: `:global(.ag-theme-algo .ag-row) { min-height: 36px }`
- Rationale: CSS min-height conflicted with JS rowHeight calculation, causing visible 
  horizontal strips (gaps) between rows on mobile
- Solution: Set rowHeight in ag-Grid JS config using `_isMobile` reactive computed 
  value (true when `window.innerWidth < 720`)
- Result: Row height synchronized between CSS rendering and ag-Grid's internal grid 
  calculation; no visual gaps on mobile

**Mobile viewport detection**:
- `_isMobile` derived from `$signals.window.innerWidth < 720` (reactive, updates on resize)
- Applied to all Pulse pulse grids instantiation
- NavBreakdown and Dashboard grids follow same pattern independently

---

## 14.6 Visual Border & Background Refinements (Sep 2026)

Four CSS-layer visual fixes shipped in commit 516937c5 refine column borders and 
row backgrounds across Pulse grids and derivatives admin page.

**Symbol column right border (neutral state)**:
- `.ag-col-sym` and `.ag-col-sym-left` now have `border-right: 0 !important` 
  (added to `app.css`)
- In neutral state (no directional move), symbol cell has no right edge stripe
- In directional state (`chg-up` / `chg-down`), only the 2px `::after` bar shows 
  via the pseudo-element, providing clean visual separation
- Sparkline column's amber left-boundary now serves as the column separator between 
  symbol and sparkline cells

**Account column left border removed**:
- `.ag-col-acct` now has `border-left: 0 !important`
- All Pulse grids (MarketPulse, PerformancePage, NavBreakdown) have no left stripe 
  on the account column trailing edge
- The `--acct-stripe` CSS variable injection is preserved in column defs for future 
  reuse but has no visual effect in current rendering
- Simplifies account cell styling; text-alignment remains right-aligned

**Underlying root symbol bar (row-und rows)**:
- `row-und` rows (e.g. NIFTY, BANKNIFTY header rows in the Snapshot/Positions grid 
  for derivatives page) now display a purple `::after` right-edge bar 
  (`rgba(192,132,252,0.80)`) on their `.ag-col-sym` cell
- Matches visual pattern of `row-pos-orphan` (amber) and `row-pos-paired` (cyan) 
  leg rows in derivatives grids
- Provides visual distinction for underlying root rows; operators quickly identify 
  grouping headers

**Legs and expiry-close directional backgrounds** (CandidateLegRow.svelte):
- `.cand-sym-acct` now shows directional background tints on candidate leg rows:
  - `cand-row-long` → `rgba(74,222,128,0.10)` (green, 10% opacity) for long positions
  - `cand-row-short` → `rgba(248,113,113,0.10)` (red, 10% opacity) for short positions
  - `expiry-band-close` → `rgba(251,191,36,0.12)` (amber, 12% opacity) for expiry-close 
    positions
- Previously only a per-account 14% color-mix tint was applied (faded, no directional 
  semantic)
- Now directional cell backgrounds provide clear visual signal for position polarity; 
  operators see at a glance which legs are long (green) vs short (red) vs approaching 
  expiry (amber)

**Vertical cell divider consistency (Sep 2026, commit 645e9a45)**:
- Derivatives Legs, Snapshot, and Exp-close tabs now inherit the ag-Grid `.ag-theme-algo` 
  vertical cell divider (hairline separator between columns) consistently. Previously, 
  hand-rolled row components bypassed the ag-Grid SSOT styling rule. All tabs now render 
  uniform column spacing via the shared ag-Grid CSS baseline.

**Impact**: Refined visual hierarchy across MarketPulse and derivatives admin pages. 
Column borders now cleaner; direction bars and backgrounds carry clearer semantic 
meaning. No functional changes; pure CSS refinement improving readability and 
operator navigation speed.

---

## 15. Row Grouping (postSortRows)

After ag-Grid's per-column sort, the component applies two grouping strategies:

**Option underlyings grouping**:
1. Scan `unifiedRows` and identify every underlying (from `row.underlying` field)
2. For each underlying, collect all CE/PE rows that reference it
3. Within each group, preserve ag-Grid's sort order (already applied)
4. Rows without an underlying (cash equity, indices) remain individually sorted
5. Detached symbols (operator drag-to-separate) sort individually at end of bucket

**Manual group order override (commit 951c7b2e)** — When the operator clicks the ▲/▼ 
buttons on a mover row or uses the UI to set a custom group ranking:
- `groupOrder` rank map is populated in persistent cache (`rbq.cache.pulse:groupOrder`)
- Groups with assigned ranks sort by rank value (lower rank = higher in list)
- Groups with no rank fall after all ranked groups, sorted alphabetically
- Affects positions/holdings/watchlist grid row order — groups respect the operator's 
  explicit ordering preference across all grids
- Movers grid (winners/losers) continues to sort by |change_pct| magnitude — unaffected 
  by groupOrder (read-only refresh every 30s)
- Rationale: operator-curated group priority persists across page reloads and drives 
  consistent ordering across all portfolio grids

**Order-pair grouping** (Aug 2026):
- Rows with matching `pair_group_key` are kept adjacent: parent row immediately followed by all 
  child rows. This grouping applies AFTER option-underlying grouping and is independent of 
  column sort direction
- When a user sorts by any column (P&L, qty, etc.), paired rows stay visually grouped, ensuring 
  operators see related positions together
- Rationale: parent-child order relationships should remain visible on the grid regardless 
  of operator sort preferences

**Pair-group sort restoration with account-scoped composition (Oct 2026, commits 
09ec8c6f, 929a772c, 2bd4b3dc)** — The sort adjacency system now preserves underlying-block 
grouping while applying account-then-pair ordering within each block. 
`pairGroupSort.js:sortRowsByPairGroup()` (Derivatives Legs grid) applies sort key 
`${account}|${pair_group_key}` to keep auto-paired legs adjacent by account scope. 
`_pairGroupPostSort()` (MarketPulse Positions grid) composes underlying-block preservation 
with account-then-pair ordering applied only WITHIN each block (never across blocks), and 
the `pairGroupSort.js` orphan branch is now account-scoped (previously a bare global key 
clumped every account's orphans together at the end instead of each account's own orphans 
sorting to the end of that account's own cluster). PerformancePage's Positions grid (commit 
2bd4b3dc) fixes the same bug by dropping a redundant earlier `pairGroupSort()` call that 
corrupted the block-anchor computation — composition is now consistent across both pages. 
Invariant: account is the PRIMARY sort segment (operator-specified), then pair group within 
account, with that account's orphans last within its own cluster. Rationale: auto-pair groups 
are ephemeral and can shift on poll cycles (lot-waterfall matching); sort adjacency helps 
operators track which legs belong together. (Manual pins, which once also fed this sort, were
removed 2026-10-17.)

**Preserve order of** — ag-Grid's per-column sorts (Day P&L, P&L %, volume, etc.) apply BEFORE 
regrouping; no re-sort happens inside groups. If the operator sorted by P&L descending, 
the highest-P&L option contract remains highest within its underlying block, and paired 
child rows remain adjacent to their parent.

**Pinned-bottom rows** (TOTAL) — outside the sortable body; not affected by regrouping

---

## 16. LTP + Chg% Tick/Poll Flash (reversed 2026-10-19 — Chg% now flashes too)

**REVERSAL (2026-10-19)**: this section previously restricted flashing to the LTP
column only, with Chg%/Day P&L/P&L explicitly static. The operator explicitly requested
consistent background+text flash for LTP **and** Chg%, everywhere in the app ("ltp and
chg% should flash"). This section now documents the REVERSED rule — Chg% flashes; Day
P&L and P&L are UNCHANGED (still static on Pulse; see below).

Root cause of a separate, co-discovered rendering bug fixed the same day: every
flashing cell also carries a directional `!important` color class
(`.ltp-day-pos/neg/flat`, `.cell-pos/neg/flat`). An author `!important` declaration
always beats a `@keyframes` `color` property regardless of specificity, so any earlier
attempt to animate `color` inside a flash keyframe was silently discarded — only the
background pulse ever rendered. Fixed by animating `-webkit-text-fill-color` instead of
`color` in the shared `tf-up`/`tf-down` keyframes (`tf-pnl-up`/`tf-pnl-down` in
app.css) — a distinct property the `!important` rule never touches, supported in
Chrome, Firefox, and Safari for plain text. End value `currentColor` resolves back to
whatever `color` the `!important` rule set, so the flash fades INTO the real directional
color rather than away from it.

**Flash scope (2026-10-19)**:
- LTP column: flashes on every SSE tick (4Hz) and broker poll update
- **Chg% column (reinstated 2026-10-19)**: flashes `tf-up`/`tf-down` when its OWN
  displayed value genuinely changes between polls. Chg% (`day_pnl_pct`) has no live-tick
  source — it is poll-only, computed by the column's own `valueGetter`
  (`_dayPnlPctValueGetter` in `pulseColumns.js`) from `day_pnl`/`_prev_market_value`,
  never itself a field on the raw row — so it reuses the SAME poll-diff `_mpFlash`
  instance (threshold 0) that already drives Day P&L/P&L elsewhere in
  `MarketPulse.svelte`, keyed by the row's own unique identity (`row.key`, e.g.
  `"SYM::ACCT__pos"`) rather than bare symbol (the Positions grid is one row per
  account — a shared per-symbol key would let two accounts collide their writes onto one
  baseline). An LTP tick ALONE — with no change in the polled day_pnl — does NOT flash
  Chg% (nor Day P&L/P&L); those remain genuinely poll-only signals.
- Day P&L and P&L columns: **still no flash applied on Pulse** (static styling only) —
  this part of the original rule is UNCHANGED; the operator's request was specifically
  "ltp and chg%", not Day P&L/P&L.
- Derivatives page (outside Pulse, different by design):
  - Snapshot and Legs LTP cells flash on live ticks only; poll updates refresh the
    displayed value but do not feed the flash tracker
  - Legs Chg% cell flashes with the SAME key as its LTP cell (`leg:<k>:ltp`). Chg% there
    moves in lockstep with LTP against a fixed prev_close, so it tracks LTP. Closed
    (qty=0) legs do not flash, since their price is frozen
  - OptionsPayoff card: the Spot value flashes on quote updates, and the Chg% chip flashes
    in the direction of the real tick-to-tick move (not the sign of the day's % change).
    Fixed 2026-10-19: the chip now uses the SAME `tf-up`/`tf-down` background mechanism
    as its own Spot value (`_spotFlash.classOf('chg')` directly), replacing the old
    text-only `_tcFlashClass`/`.ltp-tc-flash-up/down` path — confirmed to have ZERO
    visible effect (same `!important`-vs-`color` bug described above)
- Alpha consolidation (2026-10-19): the global `.tf-up`/`.tf-down` alpha was bumped from
  0.13 to 0.22 — the value Derivatives' Snapshot/Legs-anchor row already used — so the
  Legs grid's real leg rows and its own underlying-anchor row sitting right next to each
  other no longer flash at visibly different intensities. Derivatives' page-scoped
  duplicate keyframes (`tf-pulse-up`/`tf-pulse-down` + `-fs` variant) were deleted;
  `.tf-up`/`.tf-down` is now sourced from ONE place (app.css) everywhere, including the
  fullscreen boost (`.fs-card-on .tf-up`/`.tf-down`, 0.42 alpha, global rule).
- **Magnitude-tiered flash variants removed**; uniform `tf-up`/`tf-down` CSS animation 
  applied to all flashing columns

**Flash animation** (uniform across all tickers):
- Single directional flash class: `tf-up` (price rise) or `tf-down` (price fall)
- Duration: 300ms (Pulse) / 350ms (global `.tf-up`/`.tf-down` default, see app.css);
  background animates from directional color (0.22 alpha) to transparent, and — 2026-10-19
  — `-webkit-text-fill-color` animates from white to `currentColor` in lockstep
- Text-color flash (`.ltp-tc-flash-up` / `.ltp-tc-flash-down`) is a separate, TEXT-ONLY
  helper (`_tcFlashClass`) still used by PerformancePage's own LTP cell; no Pulse cell
  applies it, and OptionsPayoff's CHG% chip stopped using it 2026-10-19 (see above) —
  this helper has the same `!important`-vs-`color` rendering gap described above and is
  a known remaining dead/no-visible-effect text flash on PerformancePage, out of scope
  for this fix
- Zero-guard: non-positive live values treated as "no live tick" (prevents phantom delta)
- Threshold: 0.001 (epsilon) prevents false flashes on identical floats due to effect 
  re-runs

---

## 17. Derivatives P&L Formula (EXP)

The expected (EXP) P&L stat appears in two surfaces: the **Legs grid TOTAL row** (on 
`/admin/derivatives` page) and the **payoff overlay stat** (when viewing payoff chart). 
Both must stay in sync via a canonical formula.

**`_legsExpPnlTotal` contract**:

```
_legsExpPnlTotal = 
  Σ[F&O open legs](intrinsic_at_spot + realised)
  + Σ[F&O closed legs](realised or pnl)
  + Σ[equity legs](linear profit via _equityLinearLegs)
```

**Three-component breakdown**:

1. **F&O open legs** (qty ≠ 0) — remaining contracts still open at expiry. Formula:
   `expiryPnl(row, spot) + (row.realised || 0)`
   - `expiryPnl()` computes intrinsic value at current spot price
   - `row.realised` is added for partial-close positions (contracts closed earlier 
     in the same day; locked-in profit)
   - Example: long 2 CE 2850 spot 2875, 1 contract closed for +30 profit
     → `2 × (2875 − 2850) = +50` (intrinsic) + `30` (realised) = `+80`

2. **F&O closed legs** (qty = 0) — entire position exited today. Formula: 
   `row.realised || row.pnl || 0`
   - When qty is 0, the entire position was closed; realized P&L is locked
   - Value is certain, independent of current spot price
   - Example: sold 2 CE 2850 short, covered today for +100 profit
     → contributes +100 to total
   - **Expiry P&L fix (commit 90d3735f)**: Kite returns `realised=0` for options settled
     at expiry; the actual P&L is stored in `c.pnl` instead. Formula now checks 
     `realised || pnl || 0` instead of `realised || 0` alone. This ensures the Legs grid 
     TOTAL row matches the sum of individual leg rows when options expire.
   - Note: closed legs previously skipped (continue statement) — now included

3. **Equity legs** — stocks in the strategy. Linear profit via 
   `(spot − cost_basis) × qty`. Handles exited equity via `opening_qty` fallback 
   (when qty=0 but opening_qty > 0). Proxy legs included via beta-adjusted quantity 
   (e.g. 0.8× hedging qty).

**Per-leg display in Legs grid**:

A helper `_legExpPnlDisplay(leg, spot)` provides the per-cell EXP value:
- **Open leg** (qty ≠ 0): `expiryPnl(leg, spot) + (leg.realised || 0)`
- **Closed leg** (qty = 0): `leg.realised || leg.pnl || 0` (not "—", fully realized)
- Replaces direct `expiryPnl()` calls; ensures closed legs show locked-in values

**Unified Exp P&L path (2026-09 redesign)**:

Both Pulse/NavStrip/Snapshot and Legs grids now share the same underlying `expiryPnlWithRealised()` 
logic (frontend/src/lib/data/expiryPnl.js), ensuring consistent projections across all surfaces. 
The shared formula handles partial-close splits (when `overnight_quantity` differs from current `qty`, 
indicating intraday partial exits — applies the realised P&L correctly to both open and closed legs). 
Fixes include: weekly-symbol strike parsing via reusable `decomposeSymbol.js`, futures valuation 
at spot (not future's own LTP), and MCX lot→contract scaling. NOTE: partial-close unification 
pending live-account empirical check on Kite `average_price` behavior (cost-basis vs. 
breakeven-folded after partial close).

### 17.0 Day P&L Formula Reference — Three Cases (HISTORICAL — Snapshot Edge-Case Rescue)

The day P&L for any position depends on its lifecycle state. Three canonical cases 
apply universally across all surfaces (Pulse grids, NavStrip, Dashboard, derivatives Legs):

**Case 1: New position today** (oq = 0, qty > 0, pnl ≠ 0)
- Condition: Position opened intraday; no overnight quantity
- Formula: `day_change_val = pnl` (broker P&L is the authoritative value for new-today positions)
- Fallback (backstop applied in `apply_day_change_backstop`): when `day_change_val = 0` but 
  `pnl ≠ 0`, use pnl directly

**Case 2: Closed overnight** (oq > 0, qty = 0, pnl ≠ 0)
- Condition: Position held overnight, fully exited today
- Formula: `day_change_val = (exit_price − close_price) × overnight_qty`
- Fallback (backstop applied): when `day_change_val = 0` but `pnl ≠ 0`, recompute via 
  `pnl − (close_price − avg_price) × overnight_qty`
- Note: `close_price` must be frozen `previous_close` (prior session settlement), not Kite's 
  mutable `close_price` field

**Case 3: Closed intraday** (oq = 0, qty = 0, pnl ≠ 0)
- Condition: Position opened and closed on the same trading day
- Formula: `day_change_val = pnl` (realised P&L from the round-trip)
- Hygiene (commit ed63b9fe): only zeroed when `abs(pnl) < 0.005` (break-even); when 
  realised gain/loss exists (pnl ≥ 0.005), `day_change_val` is preserved
- Impact: operators now see realised P&L for same-day closes instead of 0
- Surfaces affected: Pulse positions grid, Derivatives Legs grid (CandidateLegRow), 
  NavStrip P pill (positions day P&L), Dashboard

**Payoff chart sync — dual-offset behaviour**:

The payoff overlay now applies **two distinct offsets** to keep chart curves and tooltip 
stats in sync:

- **`chartPnlOffset` (= `realizedPnl` = full BS-vs-broker drift)** — applied ONLY to 
  `today_value` in the `adjustedPayoff` curve. This is the cumulative difference between 
  Black-Scholes Greeks calculations and the broker's actual position snapshots (e.g., 
  rounding on MCX lot fills, slippage on partial closes).

- **`expiryPnlOffset` (= Σ closed-leg P&L)** — applied ONLY to `expiry_value` (expiry P&L 
  at current spot). For **closed legs** (qty=0), uses `c.realised || c.pnl || 0` to 
  capture locked-in settlement gains. For **open legs** (qty≠0), uses `c.realised || 0` 
  only (excludes `c.pnl` to avoid double-counting unrealised MTM). This ensures the 
  payoff chart's expiry curve shifts to reflect actual settlement P&L, matching the 
  Legs grid TOTAL row.

**Effect on tooltip EXP stat**: At the current spot price, tooltip EXP now equals 
`expiry_value_at_spot + expiryPnlOffset = _legsExpPnlTotal`. The full `chartPnlOffset` 
(which includes broker MTM noise with no meaning at settlement) is excluded from the 
settlement-time EXP calculation, preventing tooltip drift.

Before this fix, closed legs (options settled at expiry with `realised=0, pnl≠0`) were 
skipped in `expiryPnlOffset` calculation, causing the payoff chart expiry curve to diverge 
from the overlay TOTAL stat and the Legs grid TOTAL row.

**Backend `_expPnlByRootMap` accessor**:

For Snapshot EXP column (MarketPulse Derivatives view):
- **Open leg** (qty ≠ 0): `expiryPnl(c, spot) + (c.realised || 0)`
- **Closed leg** (qty = 0): `c.realised || c.pnl` (locked value, not null/empty)

### 17.1 Payoff Chart Spot Price Resolution — Held Real Anchor vs Front-Month Browsing Default

**Superseded 2026-12-02** — the "always front-month for Snapshot/NavStrip, anchor-only-for-the-Payoff-marker"
split documented below (Sep 2026, commit b1b946a8) was an **operator-confirmed design at the time**, but
produced a visible, confusing mismatch for GOLD/GOLDM/SILVER/SILVERM specifically: their futures trade on a
wider cycle than their options (a held December option's real settlement partner is the February future, not
December), so front-month and the real anchor are genuinely different contracts/prices for these four roots —
unlike every other MCX root, where front-month already equals the anchor. Operator: "whatever you show in
payoff layover for underlying price, show it in position legs of derivatives too and snapshot and other
places. It should be consistent across." This reverses the split below for any HELD position; an unheld/
browsing-only root is unaffected.

**Current rule**: when a position is HELD for a root, Snapshot/NavStrip/Pulse now resolve the SAME real
settlement-anchor contract the Payoff marker already used — `backend/api/schemas.py:PositionRow.
underlying_anchor_contract` (stamped in `positions.py:_enrich_position_greeks`, from the same
`option_underlying_quote_key()` call that prices `underlying_ltp`), picked per root via
`resolveUnderlying.js:pickHeldAnchorContract()`/`resolveDisplayUnderlyingTs()`, and live-ticked via
`resolveAnchorContractSpot()` (the same Tier-1-live-tick/Tier-2-fallback core `payoffSpot` itself uses).
`underlyingSpotStore.svelte.js:getUnderlyingSpot(root, anchorTs)` and `pulseLoad.js:collectUnderlyings()`
carry the same fix. A root with NO held position keeps the original front-month resolution below exactly —
that case is unaffected and is not a regression.

**Unheld/browsing-only root (front-month, unchanged from the original design)**:
- `_undLive` derived in `+page.svelte` iterates `_underlyingQuoteKeys` and resolves each
  root via `resolveUnderlyingTradingsymbol()` to the front-month contract (e.g., MCX
  "CRUDEOIL" → "CRUDEOIL26OCTFUT"; index "NIFTY" → "NIFTY 50") when no held position's real
  anchor is available.
- Both the held-anchor and front-month paths read `liveSnap(tradingsymbol)?.ltp` (SSE, 4Hz),
  falling back to batchQuote cache.

**Payoff overlay marker (unchanged — this is the value every other surface now matches for a held root)**:
- `payoffSpot` derived in `+page.svelte` Tier 1 reads `liveSnap(anchor)` where
  `anchor = strategy?.spot_anchor_contract` (the contract the backend priced the curve
  against), via the shared `resolveAnchorContractSpot()` core.
- Tier 2 falls back to `strategy?.spot` (backend's resolved anchor-contract price).
- Tier 3 falls back to `liveSpot` (front-month) when strategy not yet loaded — identical to the
  held-anchor-unavailable fallback the other surfaces now also use.

**Spot price tick refresh** — all surfaces refresh immediately on SSE tick arrival (4Hz), whichever
contract (front-month or real anchor) they're currently resolved to; poll-driven batchQuote completions
trigger re-derive via `_quoteGeneration` counter.

**Rationale (current)**: a held position's real settlement-anchor contract is the single number that
actually matches that position's P&L math, so every surface showing "this underlying's price" for a held
root now shows that number, never an independently-derived front-month guess that can diverge from it. An
unheld/browsing root still shows front-month, since there's no anchor to prefer and front-month remains the
correct generic "what's the market doing" default there.

### 17.2 OptionsPayoff Overlay — SPOT and CHG% Flash on Tick

The payoff overlay's live price display now includes directional flash feedback on each 
tick update. SPOT value shows a 300ms background flash (`tf-up` / `tf-down` CSS class).
CHG% used to display a separate text-color flash (`ltp-tc-flash-up` / `ltp-tc-flash-down`)
— **superseded 2026-10-19**: that text-only path had zero visible effect (an author
`!important` color rule always beats a `@keyframes` `color` property), so CHG% now uses
the SAME `tf-up`/`tf-down` background mechanism as SPOT (`_spotFlash.classOf('chg')`
directly — see §16). The CHG% flash direction still follows the real tick-to-tick move
of the CHG% value, not the sign of the day's % change. This gives consistent visual
feedback across all derivatives surfaces.

### 17.3 Options Payoff Chart Legend

The payoff overlay chart displays two P&L curves with the following legend labels:

**Legend items**:
- **"Day P&L"** — amber solid curve representing today's P&L (marked-to-market at today's spot)
- **"Exp Val"** — dashed blue curve representing expiry P&L (P&L at option expiration, assumes
  spot remains at current level through expiry)

**Chart behavior**:
- Y-axis shows profit/loss in currency units
- X-axis shows underlying spot price range (±range around current spot)
- Solid curve (P&L) updates every tick as spot price changes during the session
- Dashed curve (Exp P&L) updates when strategy or spot price changes materially
- Intersection of curves shows current spot price and live P&L / expiry P&L alignment

### 17.4 Candidate Leg Row — Pending Qty Chip

The Legs grid now displays a qty chip per row that reflects both closed and pending-order 
states.

**Data source**: `openOrderQtyBySymbol` store (`src/lib/data/openOrdersStore.svelte.js`)
— symbol-to-pending-qty map, co-polled with chase orders.

**Display logic**:
- If `isClosed === true`: show `closed` chip (muted / grey text)
- Else if `pendingQty > 0`: show `{pendingQty} [open]` chip + remaining qty in a separate span
- Else: show plain qty (no special marking)

**Use case**: Operators tracking partial-close executions see which legs have open 
cancel/reduce orders queued, preventing accidental double-reduces.

### 17.4a Derivatives Legs — Dedicated Chg% Column (Sep 2026, commit 6310d70f)

The Derivatives Legs grid now includes a dedicated **Chg%** column immediately after the 
LTP column, displaying intraday price change percentage for each leg.

**Column definition**:
- **Header**: "Chg %" (displayed with canonical text color)
- **Width**: 56px (compact, right-aligned)
- **Value** (commit d8633d4e, chg% SSOT): `CandidateLegRow._chgPct` reads primary 
  source from `positionsDerivedStore.byKey[c.symbol]?.chg_pct` (eliminates race 
  condition on tab return where `c.chg_pct` is null during re-fetch). Falls back to 
  computed `(ltp − prev_close) / prev_close × 100` → `c.change_pct` (broker-supplied 
  field when computed value unavailable)
- **Format**: Percentage with % suffix (e.g. "+2.45%", "−1.30%"); null → "—"
- **Styling**: Directional text color via `cell-pos` / `cell-neg` / `cell-flat` (green 
  for positive, red for negative, gray for zero or stale close)

**CSS and flash animation**:
- CSS class `cand-chg-sep` applied to column header and all cells (inset right-border 
  separator, matching left/right grids)
- **Flash class**: the Chg% cell reuses the LTP cell's flash key `leg:${k}:ltp` (no
  separate `:chg` key). It flashes (`.tf-up` / `.tf-down`) on the same 4Hz SSE tick loop
  that drives LTP, since Chg% moves in lockstep with LTP against a fixed prev_close.
  Closed (qty=0) legs do not flash
- Flash timing: sub-second, same cadence as LTP flash

**chg% SSOT pattern (Sep 2026, commit d8633d4e)**:
Same pattern applied in `pulseColumns._dayPnlPctValueGetter` — Pulse grid chg% cells 
read primary source from `positionsDerivedStore.byKey[row.tradingsymbol]?.chg_pct` 
before falling back to `row.change_pct`. This ensures all chg% displays (legs, pulse 
grids, snapshot card) draw from a single canonical store, eliminating stale values 
during tab switches and re-fetch cycles.

**Impact**: Operators now see live per-leg price change% in the Derivatives Legs grid, 
synchronized with intraday tick updates. Chg% flash provides consistent visual feedback 
alongside LTP flash. Race-condition protection via store-first read ensures chg% remains 
populated during tab hibernation exit and market-state transitions, reducing need to 
cross-reference to MarketPulse or other surfaces.

### 17.4b Legs Totals Row — Amber Container Background Only

The Legs grid pinned-bottom TOTAL row now displays with **amber container background only** 
(no green/red cell backgrounds on individual P&L values). This simplifies visual hierarchy 
and prevents color confusion when the TOTAL is positive or negative.

**Styling change**:
- **Removed**: Per-cell green/red background (`cand-pnl.cell-pos` / `cand-pnl.cell-neg`) 
  was previously applied to Day P&L and P&L cells in the TOTAL row
- **Retained**: Amber row container background (22% opacity) distinguishes totals row 
  from data rows; border styling maintained
- **Text color**: Directional text colors (`cell-pos` green, `cell-neg` red) remain for 
  all numeric columns; this provides directional feedback without duplicate cell backgrounds

**Rationale**: Amber container background is sufficient to mark the totals row. Per-cell 
backgrounds create visual noise and complicate the layout when TOTAL P&L is large/positive. 
Text color alone preserves directional information without redundancy.

### 17.5 Candidate Leg Row DOM Order and Derivatives Grid Picker Sort

**Leg row DOM order** (Aug 2026, commit e6656b7e):
- Checkbox now renders **BEFORE** the pos_state (St) cell in CandidateLegRow
- St cell position shifts after checkbox (previously St was rendered first)
- Improves keyboard tab order and accessibility in the derivatives Legs grid
- CSS grid layout updated: `.cand-grid` now defines `grid-template-columns: auto 38px ...`
  where `auto` is the checkbox and `38px` is the St cell width

**Underlying options picker sort** (Aug 2026, commit e6656b7e; updated commit 58d8bed6):
- `underlyingOptionsForPicker` Tier 1 + Tier 2 now sort by **total absolute quantity
  descending** (then alphabetical), instead of purely alphabetical
- Tier 1 groups option positions; Tier 2 groups futures positions. The sort key reflects
  the sum of all contract quantities per root, giving priority to the operator's most
  significant position. Example: CRUDEOIL with 2 lots (200 contracts) ranks above COPPER
  with 2 small option legs (qty 4 contracts total)
- Operators see underlyings with the largest total quantity first when selecting roots

### 17.6 Expiry-Close Analysis — "Exp close" Badge Counts

The derivatives page's expiryCloseAnalysis feature identifies ITM/OTM options approaching 
expiry and organizes them into bands (close, netted, OTM). Badge counts in the UI reflect 
the number of ITM positions requiring action.

**Candidate filtering rule** (commit 9becba9f):
- `annotateOptionCandidates()` now skips all qty=0 (closed) positions before analysis
- Applies **regardless of whether an expiry filter is selected** — prevents false amber 
  "Exp close" badge counts from stale closed legs leaking into `computeExpiryBands`
- Previously: with an expiry filter active, closed positions (qty=0) passed through to 
  band computation, inflating close/netted/OTM counts with settled-away legs
- Now: only live, open positions (qty≠0) contribute to expiry-band analysis

**Data flow**:
1. `buildCandidatePositions()` collects real/provisional/draft F&O positions
2. `annotateOptionCandidates()` filters qty=0 rows (closed positions)
3. `computeExpiryBands()` organizes remaining rows into close/netted/OTM bands
4. UI renders badge counts + band tables from filtered set

**Impact**: Operators see accurate close-action counts; stale in-session closed legs no 
longer spike the orange "Exp close" badge count after partial closes.

### 17.7 Candidate Position Filtering — Closed Positions (qty=0) Now Always Included

The `buildCandidatePositions()` function in `frontend/src/lib/derivatives/pageLoad.js` 
includes all F&O positions regardless of whether their symbols are present in Kite's 
instruments master dump. Previously, closed F&O positions (qty=0) whose symbols were 
absent from the instruments cache were silently excluded, causing their locked-in P&L 
to vanish from exp P&L totals.

**Filtering gates** (three places where qty=0 now bypasses filters):

1. **Expiry filter** (line 311) — `if (qty !== 0 && !matchExpiry(sym)) continue;`
   - Closed positions pass through regardless of selectedExpiries filter
   
2. **Instrument cache lookup** (line 314) — `if (!_inst && qty !== 0) continue;`
   - Closed positions no longer require instrument lookup success
   - Critical for deep OTM options and low-liquidity contracts absent from Kite's master
   
3. **Expired contract filter** (line 316) — checks if contract expiry < today
   - `if (_inst?.x && _inst.x < todayIST() && qty !== 0) continue;`
   - Closed positions bypass the contract-expiry cutoff
   - Settled contracts are accepted in candidatePositions

**Impact on exp P&L totals**:
- **`_legsExpPnlTotal`** — now includes realised P&L from closed legs even when 
  instruments are missing from Kite's dump. Example: deep OTM MCX option sold for +500, 
  now expired and removed from master; closed position (qty=0) previously excluded, now 
  contributes +500 to total.
  
- **`_expiryPnlOffset`** — payoff chart expiry curve now shifts to include closed-leg P&L, 
  matching the Legs grid TOTAL row.

#### 17.7a Closed-leg checkbox stays live in the Legs grid (2026-12-01)

A closed leg (qty=0) in `CandidateLegRow.svelte` sits in the grid dimmed, because the row is
marked `cand-closed` and sorted to the end of the list. The dim applies to every direct child
cell EXCEPT the payoff-include checkbox (`.cand-pin-cb`), so the checkbox always reads as a live,
toggleable control. Before this change the whole row, checkbox included, was dimmed to
`opacity: 0.45`. That made the checkbox look disabled even though it was fully functional. A
parent's `opacity` composites every descendant, so a child could not restore its own opacity.

- **Behaviour is unchanged.** Unchecking a closed leg still drops its realised P&L from the payoff
  offset (`_expiryPnlOffset`), and from every TOTAL-row aggregate gated on `_isLegEnabled`. Only
  the visual changed.
- **Closed rows stay non-clickable for close.** `cursor: default`; `isClosable` is false for
  `qty = 0`.
- Pointers: [CandidateLegRow.svelte](frontend/src/routes/(algo)/admin/derivatives/CandidateLegRow.svelte)
  `.cand-row.cand-closed > :not(.cand-pin-cb)` (the dim rule) and `isClosable`.
- Invariant: a dimmed-looking row must never make a functional control look disabled. Dim only the
  non-interactive cells.
  
- **`_expPnlByRootMap`** — NavStrip P3 per-root exp P&L now includes settled positions' 
  realised/pnl values via `_legExpPnlDisplay`.

**Closed leg P&L source** — per `_legExpPnlDisplay()` helper:
- Uses `leg.realised || leg.pnl || 0` (checks both fields; Kite returns `realised=0` 
  when options settle at expiry, storing actual P&L in `pnl` instead)
- No sensitivity to spot price (position is flat, P&L is locked)

### 17.8 Derivatives Tick Flash — LTP and Day P&L Surfaces (Sep 2026)

Tick flash (directional color animation on SSE ticks) now extends to derivatives 
surfaces beyond positions/holdings grids, providing real-time visual feedback 
across all Pulse + derivatives pages.

**Derivatives Legs LTP cell flash** (commit 307a8c5a):
- LTP value flashes on tick via the `:ltp` key: background pulse (`tf-up`/`tf-down`)
- The Chg% cell on the same row reuses the `:ltp` key, so it flashes in step with LTP.
  The former separate `:chg` key was removed (2026-10-19)

**Derivatives Snapshot (by-underlying) Day P&L cell flash** (commit 307a8c5a):
- Per-root Day P&L cell now receives tick flash keyed on `${underlying}:day_w` SSE updates
- Animation class: `.tf-up` (green cascade, positive move) or `.tf-down` (red cascade, loss)
- Fires on every 4Hz SSE tick when underlying LTP changes; provides immediate P&L feedback

**Payoff Overlay Spot price + Day P&L flash** (existing, sec 17.2):
- Spot price display continues to use `.tf-up`/`.tf-down` background flash on quote updates
- Day P&L row in the overlay stat now also flashes on postback fill or 5s poll cycle
- Both animations synchronized (same duration, same directional tokens)

**Impact**: Operators see unified flash feedback across MarketPulse grids, 
derivatives Legs grid, Snapshot grid, and Payoff overlay — consistent visual 
language for real-time price and P&L movement throughout the platform.

---

### 17.9 Derivatives Spot Price SSOT — Front-Month Unified Resolution (Sep 2026, refined Sep 2026)

The derivatives page (`/admin/derivatives`) resolves underlying spot prices through 
a unified front-month path shared with Pulse grids and NavStrip (see §17.1 for the 
payoff marker's separate anchor-contract resolution). Previously it used a separate 
`batchQuote` stack throttled at 4 Hz and gated on `isMarketOpen()`, causing MCX evening 
session spot prices to go stale after NSE closed at 15:30 IST (commit 3f909237, 
refined commit b1b946a8).

**Problem fixed**:
- Snapshot grid (by-underlying summary table) and NavStrip's Exp P&L both needed to 
  resolve MCX synthetic roots (e.g., "CRUDEOIL") to actual tradeable contracts 
  (e.g., "CRUDEOIL26OCTFUT") via `resolveUnderlyingTradingsymbol()` — previously 
  they diverged, showing different contracts or going stale at NSE close.
- Operators viewing MCX positions after 15:30 IST (during S2 state) saw stale NSE 
  spot prices instead of live MCX mid-session ticks.
- Derivatives Greeks and NavStrip Exp P&L calculations depended on these stale values, 
  causing analytics to lag the live market.

**Implementation** (commit 3f909237, unified commit b1b946a8):
- `_undLive` derived now resolves all roots via `resolveUnderlyingTradingsymbol()` to 
  front-month contracts, iterating `_underlyingQuoteKeys` (ensures cold-start roots 
  with zero positions still populate).
- Legs grid LTP cells read `liveSnap(sym)?.ltp` first (SSE-reactive at 4Hz), 
  falling back to `legAnalytics.ltp` then broker API.
- By-underlying Spot price in Snapshot summary table resolves via 
  `liveSnap(resolveUnderlyingTradingsymbol(underlying))` — same front-month contract 
  as Legs grid and NavStrip.
- OptionsPayoff card Spot **marker** (`payoffSpot`) now uses anchor-contract 
  resolution (§17.1) to match the curve's pricing basis; **distinct from** Snapshot's 
  front-month (`liveSpot`).

**SSOT contract**: Derivatives Snapshot and NavStrip now share the same 
`resolveUnderlyingTradingsymbol()` → `liveSnap()` reactive bridge, ensuring 
spot-dependent calculations (Greeks, EV, day P&L) reflect live market ticks across 
all market states (S1–S4) without session-based staling. Payoff marker independently 
tracks anchor-contract spot (§17.1).

**Impact**: MCX spot prices, Greeks, EV, and day P&L across Snapshot, NavStrip, and 
Pulse grids reflect real-time mid-session ticks throughout the MCX trading day 
(15:30–23:30 IST), with unified front-month resolution ensuring no divergence between 
surfaces.

---

### 17.10 Legs Column Order, Model Price and Closed-Position Qty/Lots (2026-12-03)

**Derivatives Legs column order.** Header order in `+page.svelte` (~L6276–6422) matches the cell order in
`CandidateLegRow.svelte`:
- Symbol · Acct · LTP · Chg % · Lots · Model · Qty · O/N Qty · Avg · P.Close · Day P&L · P&L · P&L % ·
  Exp P&L · Extrinsic · Capt % · IV · Δ · Γ · Θ · 𝒱 · EV
- Account sits directly after Symbol (2026-11-28). St is hidden on the default Legs view
  (`legsTab === 'legs'`).
- The P&L cluster (Exp P&L · Extrinsic · Capt %) is in the same order on MarketPulse Positions. The
  Legs grid previously had Capt % before Extrinsic, and the two surfaces disagreed.

**Model price** (`PositionRow.model_price`, `backend/api/schemas.py`):
- Raw per-unit price on the same scale as `last_price`. Not qty-scaled, not diffed against prev_close.
- Futures: equals `last_price` (no vol component), available as soon as `last_price` resolves.
- Options: frozen-vol Black-Scholes/Black-76 reprice at current spot and time. It needs the leg's own
  calibrated σ, so it is populated or null together with `model_day_pnl`.
- Null (never 0) for flat rows, equity holdings and legs the reprice could not resolve this cycle.
- Computed in `routes/positions.py` (`_model_price_futures_leg_now`, `_model_price_option_leg`).
  Merged onto MarketPulse rows in `pulseUnified.js` (latest non-null leg wins) and passed through
  by `expiryPnl.js:buildPositionRowFromBroker`.
- Summing across accounts is not meaningful, so the TOTAL row leaves it blank.

**Closed F&O position Qty and Lots.** A flat (qty=0) F&O leg shows its pre-close entry size, on both
MarketPulse and the Legs grid. Kite zeroes quantity at net zero, so the backend restores the entry
lot count separately.
- Backend: `PositionRow.lots` carries the entry lot count for a closed F&O row; null for every other
  row, so an open position is never affected.
- MarketPulse: `mergePositionRows` threads `lots` onto the unified row (`pulseUnified.js`), summed
  across merged legs. **Lots** uses `lotsForRow()`, which trusts `row.lots` when present. **Qty** uses
  `pulseDisplayQty()` (`lotsForRow.js`): the base case stays `qty_pos + qty_hold`. Only when that sum
  is 0 and `row.lots` is set does it return `lots × lot_size`.
- Legs grid: `legDisplayQty()` and `legLotsValue()` (`derivativesMath.js`, `lotsForRow.js`) follow the
  same convention. Unchanged by this fix.
- Qty needs the instrument's lot size from the cache. On a cold cache it falls back to the raw 0 and
  renders "—". Lots reads `row.lots` and does not depend on the cache.
- Tests: `frontend/src/lib/__tests__/data/lotsForRow.test.js` (`pulseDisplayQty`),
  `pulseColumns.test.js`, `derivativesMath.test.js` (`legIsClosed`, `legDisplayQty`).

**Resolved (2026-12-03, operator decision).** Holdings Capt % and Model were flagged above as
disagreeing with CLAUDE.md's documented F&O-only intent. The operator's decision was to fix the
code to match intent, not to update the doc to match the code: the MarketPulse holdings filter
(`holdingsColDefs` in `MarketPulse.svelte`) now also excludes `capt_pct` and `model_price`,
alongside the pre-existing `pos_state`, `exp_pnl`, `extrinsic` exclusions. Both remain in the
Positions grid's column set. See `pulseColumns.test.js` ("Holdings column exclusion — capt_pct
and model_price are F&O-only") for the regression guard.

## 18. Sparklines

5-day sparkline column (present on all six grids) shows intraday price curve as a tiny SVG. 
Missing data falls back to flat line or blank.

**Renderer** — SVG with linear scale; responsive to container width (44px fixed)
- Missing data: blank cell (no visual feedback)
- Single point: flat line (LTP-only during warm-up or broker-empty case)
- Real curve: ≥2 points with variation

**Sparkline border parity in gainers/losers buckets** (Sep 2026, commit 7ccb2e50):
- LTP cells in the gainers/losers right-grid now render with `box-shadow: inset 1px 0 0 0 
  rgba(126,151,184,0.40)` (neutral slate) instead of `none`. This restores visual weight 
  parity with the pinned/watchlist left-grid sparkline right-borders, ensuring consistent 
  column separation across all six grids regardless of symbol category (pinned vs winning/losing).

**Fetch schedule**:
- Startup + 00:30 IST + segment opens → `_task_sparkline_warm` backend task
- Every 60 s during market hours → `_TICK_SPARK` frontend poller (mover symbols after refresh)
- Every 5 min closed hours → `_stopClosedSparkPoll` failsafe poller
- Chunked in 100-symbol batches via `fetchSparklines(pairs, 5)` from backend

**Backend endpoint** — `GET /api/market/sparklines?symbols=...`:
- Returns `{ data: { "RELIANCE": [2800, 2805, 2820, 2825, 2850], ... }, refreshed_at: "..." }`
- Implements DB-first ladder (Section 5): ohlcv_daily → daily_book → broker historical → compose fallback
- Reason field: `'live'` (today's intraday) · `'snapshot'` (EOD close) · `'ltp_only_flat_pad'` · `'single_point_pad'` · `'historical_fetch_fail'`

**Grace-window rotation** (fix for mover churn):
- When movers rotate every 30 s, new winners/losers get sparklines from prior tick + grace-window holdover
- `_prevMoverSparkPairs` stashed before `loadMovers()` so pruning doesn't drop symbols mid-render
- One-cycle grace period lets fast-moving symbols stay visible through rotation

**Merge strategy** — `_mergeSparkSeries(cached, fresh)`:
- Fresh non-array / empty → keep cached
- Cached has variation (curve) + fresh is flat → keep cached (prefer real curve)
- Fresh shorter than cached + fresh flat → keep cached
- Otherwise → take fresh

Rationale: broker rate-limited calls return `[ltp, ltp]` flat lines; prefer cached real curve 
rather than flattening the chart on the poll after a rate-limit hit.

**Ticker subscription DB backstop** — `_task_sparkline_warm` unions `daily_book` past 7 days 
with live positions/holdings to ensure symbols survive conn_service restart or broker outage. 
No gap in sparkline rendering when the connection recovers.

---

## 19. Symbol Context Menu

Right-click on any grid row (symbol cell or data cell) opens a contextual menu anchored to the 
click coordinates. Keyboard-dismissible (Esc key) and auto-closes on click-outside.

**Available actions**:
- **Open Chart** — opens `ChartModal.svelte` with the symbol pre-populated
- **Open Ticket** — opens `SymbolPanel.svelte` (order entry) pre-filled with symbol + exchange
- **Add to Watchlist** — SymbolSearchInput popup to pick a list; deduped against positions/holdings
- **Remove from Watchlist** — removes the row's watchlist-item link (not from positions/holdings)
- **Detach from Group** — unlinks the symbol from its underlying group (sorts individually)
- **View Payoff** — derivatives-only; opens analytics overlay (Greeks + P&L curve)

**Visibility gates**:
- Remove/detach — hidden for movers (read-only, refreshed every 30 s)
- Add to Watchlist — hidden for demo users (401 backend guard)
- Symbol-specific — hidden when cell is TOTAL row or `_isTotal = true`

**Deep-link actions**:
- `openChartModal(symbol, exchange)` — chart module imported, bars pre-fetched
- `openOrderTicketModal(prefill)` — prefill carries symbol + exchange + side hints
- `openActivityModal(tab)` — activity surface opened to orders/execution log tab

---

## 20. Watchlist Management

Watchlists are operator-created collections of symbols (indices, stocks, commodities, 
options chains). Each list appears as a separate tab in the left panel. The Pinned list 
is system-managed; all others are user-editable.

**CRUD endpoints**:
- `GET /api/watchlist/` — list all lists for the authenticated user
- `POST /api/watchlist` → `{ name: string, is_default: boolean }` — create
- `PATCH /api/watchlist/{id}` → `{ name, display_order }` — rename / reorder
- `DELETE /api/watchlist/{id}` — delete list + all items
- `POST /api/watchlist/{id}/items` → `{ tradingsymbol, exchange, alias? }` — add symbol
- `DELETE /api/watchlist/{id}/items/{item_id}` — remove symbol

**Display order**:
- `lists[].display_order` INT; default 500
- `watchlist_items[].display_order` INT within each list
- Frontend sort via `sortAccountsBy(lists, $orderMap)` (same helper as broker accounts)
- Persisted to DB; survives reload

**Reorder UI** — drag-and-drop or up/down arrow buttons on rows; calls `PATCH /api/watchlist/{id}/items/{item_id}`

**Add symbol flow**:
1. Operator clicks + button or types `/` keyboard shortcut
2. SymbolSearchInput autocompletes tradingsymbol via instruments cache
3. Optional alias input (display name, persisted as `watchlist_items.alias`)
4. Typeahead picks instrument → resolves exchange; direct-add defaults EQ → NSE
5. Option picker (if underlying has chains) — expiry + strike selector before add
6. `addWatchlistItem(listId, sym, exch, alias)` → refresh `activeListsStore`
7. New row appears in target watchlist tab on grid

**Watchlist cache** — `activeListsStore` (TTL.week); survives reload + deploy. Built from 
`/api/watchlist/{id}` per-list fetch; deduped in `loadActive()` via `activeIds` Set. 
Zero-LTP items rendered with sparkline baseline.

**Real-time sync** — watchlist changes trigger `activeListsStore.load()` to repaint grid 
(either `loadActive()` or explicit `activeListsStore.set([])`). TOTAL row recalculates.

---

## 21. Account Multi-Select

Per-card independent account filters — operator can scope Positions to one account 
(e.g. ZG####, intraday-only) while Holdings shows a different account (e.g. ZJ####, 
long-term holds).

**State variables**:
- `positionsAccounts: string[]` — empty = all accounts; populated = only these accounts
- `holdingsAccounts: string[]` — independent filter for holdings grid
- Both persisted to sessionStorage per-browser

**Options population** — `availableAccounts` derived from:
- Broker accounts list (from connStatus store every 15 s)
- Symbols from current pulsePositionsStore + pulseHoldingsStore rows
- Masked for demo users (ZG#### / ZJ#### instead of real codes)
- Sorted via `accountDisplayOrder` store (60s TTL cache from `/admin/brokers` priority field)

**Filtering logic**:
- `_includesPosAcct(acct)` → returns true if `positionsAccounts.length === 0` OR `acct in positionsAccounts`
- `_includesHoldAcct(acct)` → same pattern for holdings
- Applied at buildUnified input (scopes position/holding arrays BEFORE merge)

**Funds strip scope** — UNION of both pickers (shows accounts from either card)

**Prune on change** — `availableAccounts` changes trigger pruning stale selections 
(defence-in-depth for role/mask-mode changes across sessions)

---

## 22. Persistent Cache Layer

`persistentCache.js` three-tier in-memory + localStorage + fetcher pattern. 
Survives page reload + deploy; critical for instant paint after hot deploy.

**TTL buckets**:
- `TTL.week` (7 days) — watchlists, sparklines, market data snapshots; closed-hours frozen state
- `TTL.day` (24h) — past-N-day closes, static sparkline portion; resets at IST midnight
- `TTL.hour` (1h) — watchlist OHLC reference; natural refresh cadence
- `TTL.minute` (15m) — positions, holdings, funds; cache is only for instant paint
- `TTL.short` (2m) — tighter window for live-ish data when freshness critical

**Storage layers**:
1. In-memory Map (instant ~0ms) — lost on nav; survives within-session navigation
2. localStorage JSON (1-3ms read, JSON.parse cost) — survives reload + deploy + browser close
3. Caller fetcher (source of truth) — runs in background, updates both tiers on success

**Debounce on write** — 200ms per key; rapid successive writes coalesce into one fsync 
(avoids jank on mobile Safari where localStorage writes block the event loop)

**What pulse caches**:
- `md.watchlist.{id}` — per-list items + quotes
- `md.positions` — positions row data
- `md.holdings` — holdings row data
- `md.movers` — top winners/losers list
- `md.sparklines` — per-symbol 5-day price curves
- `md.symbolStore` (large blob) — every symbol's LTP + close + volume snapshot
- `rbq.cache.pulse:groupOrder` — manual underlying-group sort overrides
- `rbq.cache.pulse:detached` — symbols pulled out of their group

**Cold-reload behavior** — grid paints instantly from cache; background fetcher updates 
all tiers while the user reads the cached data. If cache is empty, fetcher runs 
on first grid mount; latency is visible but not blocking.

---

## 23. Closed-Hours Snapshot Behavior

When the market is closed, all grid data sources switch to `daily_book` snapshots 
from the last market session. The `closed_hours_or_broker()` gate centralizes this decision.

**Source tags returned by the gate**:
- `'live'` — open hours, broker data real-time
- `'snapshot'` — closed hours, from DB daily_book
- `'snapshot-fallback'` — closed hours + broker fetch failed, using old snapshot
- `'stale-live'` — market open but broker timed out; serving anti-flicker cache (≤120s old)

**Rows carry frozen state**:
- `is_animating = false` — suppresses tick-flash on snapshot rows
- `price_source = 'snapshot_settled'` / `'snapshot_unsettled'` — visual hint via `ltp-snap` CSS
- `as_of: "<ISO-8601 UTC>"` — timestamp for operator confirmation (shown in card headers)

**Grid rendering**:
- Snapshot rows render static prices (no green/red pulse, no animation)
- Card header shows "as of HH:MM IST" when `as_of` is non-null
- TOTAL rows recalculate from filtered rows (not persisted independently)

**Off-hours position snapshot filter** (commits cef00739, 5ac11f56):
- Query uses `AND (db.qty != 0 OR db.date = :today_ist)` to include positions closed intraday
- Intraday closed positions (qty=0 + date=today IST) → shown with 'closed' chip, dimmed
  (every cell except the payoff checkbox, §17.7a)
  in derivatives legs grid; frontend `buildCleanLegs()` filters these out from payoff POST
- Prior-session closed positions (qty=0 + date≠today IST) → excluded from snapshot
- Next trading day before market open: yesterday's closed legs absent, only carried-overnight 
  open positions visible, matching broker book state at next gate open

**Day P&L recomputation in snapshot mode**:
- `_positions_snapshot()` CTE `prev_batch` now uses **08:00 IST boundary cutoff** 
  (`db.captured_at >= :_prev_batch_cutoff`, where `_prev_batch_cutoff = today_ist_date - 1 day at 08:00`) 
  to match the live-path cutoff (commit b33d056b). Previously used `today_ist_midnight` (00:00 IST), 
  which after MCX settlement at 00:15 IST would incorrectly find the same-trading-day MCX close 
  snapshot as "previous" → day P&L delta ≈ 0. Now correctly excludes MCX snapshots before 08:00 IST, 
  returning yesterday's EOD total_pnl as the baseline.
- Row mapping loop recomputes `day_change_val = (ltp − prev_ltp) × qty` from the frozen
  prior-session LTP for all rows, not relying on Kite's mutable `day_pnl` field which gets
  reset to 0 at settlement
- `_build_holding_row_from_snapshot()` similarly recomputes `day_change_val = (ltp − previous_close) × qty`
  where `previous_close` is write-once (never overwritten like the broker's `day_pnl`)
- NavStrip P-slot and Pulse page grids show correct day P&L immediately after NSE/MCX
  settlement (16:15 IST, ~23:30 IST) since snapshot readers don't depend on the
  broker's zero-flash field

**Movers during closed hours**:
- Snapshot from last NSE close (persisted to `movers_snapshots` table)
- Both winners and losers rows show; sorted by `peak_pct` rather than live `change_pct`
- "Last updated: HH:MM" header shows snapshot timestamp

**Holdings LTP behavior** — distinct from positions:
- Holdings never intraday-split (no overnight_qty / day_buy/sell decomposition)
- Closed hours use `daily_book.ltp` (same snapshot)
- NOT frozen like positions (holdings don't carry intraday P&L concept)

**StaleBanner component** — shown when grid data is stale:
- Stale condition: circuit-breaker account has `last_fail > last_good`
- Message: "Data may be stale — check connection health" with link to BrokerHealthBadge
- Auto-dismisses when fresh data arrives

---

## 24. CardControls Cluster

Unified toolbar appearing on every grid (Pinned, Positions, Holdings, Movers, etc.). 
Buttons stack horizontally or wrap on mobile.

**Button order** (left to right):
1. Refresh — manual refresh for that card only (RefreshButton spinner)
2. Search (magnifier) — opens symbol search popup + type/exchange pickers
3. Download (arrow-down) — immediate CSV export of current filtered view
4. Collapse (up-arrow) — hide card body, show header only; persisted per session
5. Default Size — reset column widths + scroll position to defaults
6. Fullscreen (expand) — maximize card; CSS `fs-card-on` class; card becomes viewport-height

**Visibility rules**:
- Refresh: only in fullscreen mode (or `refreshAlwaysVisible=true`)
- Search: always visible (also via `/` keyboard shortcut)
- Download: always visible for ag-Grid cards (hidden for chart/summary cards)
- Collapse: always visible; `_effCol*` hidden state persisted to localStorage
- Default Size: visible in fullscreen
- Fullscreen: always visible

**Fullscreen behavior**:
- CSS class `fs-card-on` on `.mp-bucket-wrap` container
- `--bucket-rows` CSS var drives grid `maxHeight` (viewport height − headers − padding)
- Card scrolls independently; underlying grids still scroll
- Esc key exits fullscreen

**Refresh timestamp accuracy** (fix commit c0ce46be):
- Derivatives page `loadPositions()` now calls `lastRefreshAt.set(Date.now())` on success
- Previously, the AlgoTimestamp showed a frozen time (last manual-click only) because 
  background position polls set a local `loading` flag while `RefreshButton` watched a 
  different variable `_refreshing`. These watches were not synchronized.
- Now the timestamp advances automatically on every successful 30-second position poll cycle,
  giving operators accurate visibility into when data was last refreshed.

**Derivatives page polling schedule** (fix commit 7ed72480):
- `loadPositions()` now uses `visibleInterval` (30s cadence, continues after market close)
  — ensures EOD broker settlement data (positions marked to settlement price, cash/margin 
  adjusted) is picked up after 23:30 IST when market closes
- `loadStrategy()` and `loadUnderlyingQuotes()` remain on `marketAwareInterval` — those are 
  analytics/LTP feeds with no value after market close, and rate-limiting broker calls 
  during closed hours is counterproductive

**Search UI** (in SearchInput wrapper):
- Symbol typeahead (instruments cache, ≥2 chars)
- Exchange picker (NSE, NFO, MCX, CDS)
- Add button fires `addToWatchlistDeduped()` (hidden for demo)
- Type picker (EQ / FU / CE / PE) shown below typeahead

**CSV export** (via ag-Grid export API):
- File naming: `watchlist.csv`, `positions.csv`, `holdings.csv`, `winners.csv`, `losers.csv`
- Content: current filtered + sorted rows (not the hidden ones)
- Column header: checkbox + all visible column names
- Format: comma-separated, UTF-8, RFC 4180 compatible

---

## 25. Stale-While-Revalidate Bridge for DataStore Updates

MarketPulse applies a stale-while-revalidate pattern to prevent background data refreshes 
from flashing empty grids. When a data store (positions, holdings, movers, funds) fetches 
fresh data, the store's `.value` may transiently become `null` during the network round-trip. 
In Svelte 5, a `$derived` reading `store.value ?? []` snaps to an empty array on that null 
flicker, triggering ag-Grid's `animateRows: true` which fades in rows — making the background 
visible as a flash.

### Pattern Implementation

**Store bridge via $effect + $state** — three data stores now use an explicit bridge:

1. **`pulsePositionsStore` / `pulseHoldingsStore`** (lines 195–204):
   ```javascript
   let positions = $state(pulsePositionsStore.value ?? []);
   let holdings  = $state(pulseHoldingsStore.value  ?? []);
   $effect(() => {
     const p = pulsePositionsStore.value;
     const h = pulseHoldingsStore.value;
     untrack(() => {
       if (p != null) positions = p;  // ← skip null, keep prior snapshot
       if (h != null) holdings  = h;
     });
   });
   ```

2. **`moversStore`** (lines 569–573):
   ```javascript
   let movers = $state(moversStore.value ?? []);
   $effect(() => {
     const v = moversStore.value;
     untrack(() => { if (v != null) movers = v; });
   });
   ```

3. **`fundsStore`** (lines 763–767):
   ```javascript
   let funds = $state(fundsStore.value ?? []);
   $effect(() => {
     const v = fundsStore.value;
     untrack(() => { if (v != null) funds = v; });
   });
   ```

### Behavior

- **Fetch completes** → store.value becomes non-null → `$effect` mirrors new data into `$state`
- **Fetch in progress** → store.value goes null → `$effect` skips the assignment; local `$state` 
  retains the prior snapshot (unchanged)
- **Grid render** → derives from local `$state` (never empty during fetch)
- **Result** → background flash eliminated; grids show prior snapshot while fresh data loads 
  in background

### Related Surfaces

Same bridge applied to **PositionStrip.svelte** and **NavBreakdown.svelte** for their 
positions/holdings/funds store reads. Any new consumer of these stores that renders a 
grid or must maintain smooth UX should apply the same pattern.

---

## 26. Column Sort Now Respects User Click (postSortGroups Guard)

The `postSortGroups` function in `pulseGridSetup.js` previously reordered rows to cluster 
options with their underlying after every ag-Grid sort operation, visually nullifying the 
operator's sort click. When sorting by Day P&L descending, the underlying-grouping logic 
would reshuffle rows back into underlying clusters, ignoring the user's intent.

### Fix

Added early-return guard at the top of `postSortGroups`: when ag-Grid detects an active 
column sort via `api.getColumnState()`, the function returns immediately and lets the 
user's sort stand. Only when NO sort is active does the underlying-grouping behaviour run 
as before.

### Behavior

- **User clicks LTP column header** → ag-Grid sets sort state → `postSortGroups` detects 
  sort state via `getColumnState()` → early return → rows remain sorted by LTP (user's intent)
- **No sort active (default view)** → `postSortGroups` regroups normally → options cluster 
  with underlying
- **Result** → operator-initiated sorts are preserved; auto-grouping only applies when the 
  operator hasn't actively sorted

### Impact

Eliminates the confusing behavior where clicking a column header visually sorted for ~100ms, 
then rows shuffled back into their underlying groups. Now sorts are stable until the 
operator clicks a different column or manually resets grouping.

---

## 27. Public Performance Page CardControls Color Override

The public performance page (`/admin/perf` or similar public-facing snapshot view) displays 
CardControls icon buttons with a champagne gold color (`#c8a84b`) instead of the default 
algo-dark cyan. This visual distinction signals to external stakeholders that the view is 
a read-only performance snapshot, not an operational control surface.

### Implementation

CSS token override in the `.pub-viewport` container:
- Targets CardControls icons (refresh, search, download, fullscreen buttons)
- Applies `color: #c8a84b` to the icon elements
- Cascades to all cards rendered within the public viewport

### Rationale

Public pages (performance dashboards shared externally, performance reports for clients) 
use a different color palette from operational pages to reinforce read-only status. The 
champagne gold matches the public report's header branding and signals "data visibility, 
no editing."

---

## 28. CSS Directional Flash Tokens

Directional color animations (LTP flash, P&L changes, day % shifts) now use canonical
CSS named-color tokens from `:root` instead of hardcoded hex values. This centralizes
the color palette and ensures consistency across all flash effects.

**Solid directional tokens**:
- `--algo-green` (#4ade80) — bullish direction (price up, P&L gain)
- `--algo-red` (#f87171) — bearish direction (price down, P&L loss)
- `--algo-green-text` (#6ee7b7) — lighter tint for text on green backgrounds
- `--algo-red-text` (#fecaca) — lighter tint for text on red backgrounds
- `--algo-dim` (#94a3b8) — flat/neutral direction (no change)

**Flash animation tokens** (used in keyframes):
- `--algo-green-flash` (rgba 35% alpha) — source pulse for upward LTP flash
- `--algo-red-flash` (rgba 35% alpha) — source pulse for downward LTP flash
- `--algo-green-cascade` (rgba 13% alpha) — subtle cascade pulse for P&L gains (uniform, no magnitude tiering)
- `--algo-red-cascade` (rgba 13% alpha) — subtle cascade pulse for P&L losses (uniform, no magnitude tiering)
- `--algo-green-pnl-bg` (rgba 8% alpha) — background tint for P&L-gain cells
- `--algo-red-pnl-bg` (rgba 8% alpha) — background tint for P&L-loss cells
- `--algo-dim-bg` — neutral background for stale/flat rows
- `--algo-green-badge` — badge background for positive indicators

**Cell color classes** (apply to LTP, spot, day%, P&L, and other directional values):
- `.cell-pos` — green text (v > 0); applies `color: var(--algo-green)`
- `.cell-neg` — red text (v < 0); applies `color: var(--algo-red)`
- `.cell-flat` — dim gray text (v = 0); applies `color: var(--algo-dim)`
- `.mp-pnl-cell` — background tint (10% green or red via cascade)

**CSS rendering fix** (Sep 2026):
- `.cell-pos`, `.cell-neg`, `.cell-flat` rules now include `.ag-theme-algo` prefix
  (`MarketPulse.svelte` styles), ensuring correct ag-Grid cell specificity override.
  Positive/negative/flat values now render in correct colors across all Pulse grids
  (watchlist, positions, holdings, derivatives).

**Rationale**: Named tokens make palette tweaks mechanical (edit `:root` once → all
surfaces instantly update) and prevent color drift across flashy animations, static
backgrounds, and text labels.

---

## 29. LTP Flash Simplification

**AMENDED 2026-10-19 — see §16**: Chg% now ALSO flashes (poll-diff, reinstated per
explicit operator request). Day P&L and P&L remain static on Pulse, unchanged. The
rest of this section (dated 2026-09-15, commit 562c1a4b) otherwise still applies —
read the "Chg%" references below as superseded by §16, not as the current rule.

Only LTP column flashes on tick across all Pulse grids (HISTORICAL — see amendment
above). Chg%, Day P&L, and P&L columns remain static (no animation) (HISTORICAL —
Chg% reinstated 2026-10-19, see §16).

### Flash trigger and timing

**LTP cascade flash** (SSE-driven, sub-second):
- Fires when `symbolStore` LTP updates via WebSocket tick
- Animation: `.ltp-tc-flash-up` or `.ltp-tc-flash-down` keyframes
- Duration: 300ms; text color animates from `--algo-green-text` or `--algo-red-text`
  back to `inherit`
- Applied to: LTP cells in all grids (Watchlist, Positions, Holdings, Derivatives)
- Contrast: high (color accent on white/light text) + quick fade (not distracting)

**Chg%, Day P&L %, and P&L columns** (HISTORICAL — amended 2026-10-19, see §16):
- `change_pct` (left grid) and `pnl`/`day_pnl` columns remain static (no animation)
- `day_pnl_pct` (right grid Chg%) now flashes `tf-up`/`tf-down` on a genuine poll-diff
  value change (reinstated 2026-10-19) — no longer static; see §16 for the current rule
- Text colors and backgrounds reflect directional values; `day_pnl_pct` additionally
  flashes, the other columns above do not

**Reference price comparison**:
- **LTP flash**: text color reflects `ltp vs prev_close` direction
  - Green if `ltp > prev_close`; Red if `ltp < prev_close`; Gray if equal
- **Chg % (Pulse)**: text color reflects `change_pct`/`day_pnl_pct` vs 0 direction
  - Green if positive; Red if negative; Gray if zero
  - Right grid (Positions/Holdings) Chg% (`day_pnl_pct`) ALSO flashes `tf-up`/`tf-down`
    on a genuine poll-diff change (reinstated 2026-10-19, see §16) — no longer "static,
    no flash" as this line originally read
  - Derivatives Legs Chg% flashes with its LTP key (§17.4a)
- **Spot flash** (derivatives page): Spot LTP color same as regular LTP flash
  (reflects `liveSpot vs prev_close`)

### Directional text-color flash

Flash animation fires when text-value changes. Three directional classes (commit 562c1a4b,
2026-09-15).

**Text-color flash classes** (LTP cells; OptionsPayoff Chg% chip):
- `.ltp-tc-flash-up` — text color animates from `--algo-green-text` to `inherit`; fires
  when value increases
- `.ltp-tc-flash-down` — text color animates from `--algo-red-text` to `inherit`; fires
  when value decreases
- No animation — when value unchanged (zero-guard prevents false flashes)

**Background flash** (`.tf-up` / `.tf-down`):
- Background animates from `--algo-green-bg-strong` / `--algo-red-bg-strong` (rgba 22%
  alpha — bumped from 13% 2026-10-19, consolidation, see §16) to transparent; `.tf-up`
  fires on a rise, `.tf-down` on a fall. Also animates `-webkit-text-fill-color` (white
  → `currentColor`) in lockstep since 2026-10-19 (see §16) — NOT `color`, which an
  author `!important` rule would silently discard
- Used by the Pulse LTP column AND Chg% column (`day_pnl_pct`, reinstated 2026-10-19).
  Day P&L/P&L columns on Pulse do not flash (§16). Derivatives Snapshot Day P&L cells
  still use it (§17.8)

**Helper function locations** (in `frontend/src/lib/data/pulseColumns.js`):
- `_tcFlashClass(direction)` — returns `ltp-tc-flash-{up|down}`
- `_bgFlashClass(direction)` — returns `tf-{up|down}`

### Directional change detection

Flash animation is gated by direction detection: up, down, or flat (no change).
When value increases from prior poll/tick, applies up-direction class; when value
decreases, applies down-direction class. Zero-guard: if delta is negligible or
unchanged, no flash class applied.

### LTP cell color SSOT

The LTP cell text color is now determined by reading the per-row `change_pct` field
(left grid) or `day_pnl_pct` field (right grid) directly, eliminating divergence
risk between LTP text color and day % text color. Helper function `_ltpCellClass()`
in `pulseColumns.js` falls back to `ltp vs close_price` comparison only when the
field is absent.

### Affected columns and surfaces

**MarketPulse grids**:
- Left grid (Watchlist/Movers): `ltp` (LTP) column flashes on updates
  - Chg% column (`change_pct`): static text color only (no flash) — no poll-diff flash
    wiring exists for this left-grid column, unlike the right grid's `day_pnl_pct` below
- Right grid (Positions & Holdings): `ltp` column flashes (tick-driven); `day_pnl_pct`
  (Chg%) ALSO flashes (poll-diff, reinstated 2026-10-19, see §16)
  - `day_pnl` and `pnl` columns remain static (no animation) — unchanged

**Derivatives page**:
- Snapshot grid LTP cells flash on live SSE ticks only (poll updates do not flash)
- CandidateLegRow LTP cells flash (SSE-driven at 4Hz via `getSnapshot`); the Chg% cell
  flashes with the same key (§17.4a)
- Spot price display in OptionsPayoff card flashes on quote updates (same animation);
  its Chg% chip flashes by real tick-to-tick direction (§17.2)

**PerformancePage**:
- LTP cell uses `.ltp-tc-flash-up` / `.ltp-tc-flash-down` (text-color)
- P&L columns remain static

**Nav surfaces**:
- PositionStrip P/H pills animate on day-P&L store updates (4Hz throttle via existing logic)
- Dashboard cards use same flash tokens where applicable

### Implementation

**Keyframe definitions** (in `app.css`):
```css
@keyframes ltp-tc-flash-up {
  0% { color: var(--algo-green-text); }
  100% { color: inherit; }
}

@keyframes ltp-tc-flash-down {
  0% { color: var(--algo-red-text); }
  100% { color: inherit; }
}
```

Background cascade keyframes (tf-up/down) apply similarly with cascade tokens.

Applied via `.ltp-tc-flash-up` / `.ltp-tc-flash-down` CSS classes (500ms duration).

**Cell class logic** (from column renderer):
```javascript
const direction = newValue > oldValue ? 'up' : (newValue < oldValue ? 'down' : '');
const flashClass = direction ? _tcFlashClass(direction) : '';
// Apply flash class + persistent directional color:
if (flashClass) cellEl.classList.add(flashClass);
cellEl.classList.add(direction === 'up' ? 'cell-pos' : (direction === 'down' ? 'cell-neg' : 'cell-flat'));
```

---

## 30. Holdings & Positions Exp P&L Column Scoping

The Exp P&L and Extrinsic value columns are now scoped to positions grids only.
Holdings rows (pure equity long-term holdings, no derivatives) return null for both
columns, rendering blank cells ("—").

### Exp P&L column behavior

**Positions grid**:
- Visible for all F&O legs (futures, options)
- Formula: `expiryPnl(row, liveSpot) + (row.realised || 0)`
  - Open legs (qty ≠ 0): expected intrinsic + realized partial closes
  - Closed legs (qty = 0): locked-in realized P&L or lifetime P&L fallback
- Data source: `positionsDerivedStore.byKey[sym].exp_pnl` (5s cadence)
- **Formatting**: `aggCompact` (L/K/C notation: <1K decimal, <100K K, <10M L, ≥10M C);
  right-aligned; null → "—"
- Null for equity positions (equity has no expiry value)

**Holdings grid**:
- Returns null for all rows (holdings never have expiry value)
- Cell renders "—" (blank)
- Why: holdings are long-term equity; no derivatives overlay; expiry value concept
  does not apply

**Totals row** (Positions only):
- Pinned-bottom TOTAL row sums Exp P&L across all open/closed position legs
- Formula: `Object.values(_dayPnlByRootMap).reduce((a, b) => a + b, 0)` + expiry offset
- Visible only when positions grid active; holdings TOTAL ignores Exp P&L

### Extrinsic column behavior

**Positions grid**:
- Visible for F&O legs with `qty ≠ 0` (open legs only)
- Formula: `exp_pnl - (ltp - avg) × qty` (time value remaining)
  - Positive: call holders / put buyers still have time value at current spot
  - Zero: ATM options or no remaining time value
- Returns 0 for closed legs (qty = 0) — no remaining time value
- Returns 0 for FUT (futures have no time decay; intrinsic = total value)
- Returns 0 for equity (no optionality)
- **Formatting**: `aggCompact` (L/K/C notation); right-aligned; null → "—"

**Holdings grid**:
- Returns null for all rows
- Cell renders "—" (blank)
- Holdings never have derivatives components; extrinsic value not applicable

### Scoping implementation (frontend)

**Column factory functions** (`mkExpPnlCol`, `mkExtrinsicCol`):
```javascript
export function mkExpPnlCol(accessor) {
  return {
    headerName: 'Exp P&L',
    valueGetter: (params) => {
      const row = params.data;
      // Only for positions rows; holdings return null
      if (row._majorGroup !== 'positions') return null;
      return accessor(row)?.exp_pnl ?? null;
    },
    // ... formatting, styling
  };
}

export function mkExtrinsicCol(accessor) {
  return {
    headerName: 'Extrinsic',
    valueGetter: (params) => {
      const row = params.data;
      // Only for positions; holdings & equity return null
      if (row._majorGroup !== 'positions' || row.kind === 'eq') return null;
      const exp = accessor(row)?.exp_pnl;
      const intrinsic = (row.ltp - row.avg_pos) * row.qty_pos;
      return (exp != null ? exp - intrinsic : null);
    },
  };
}
```

**Rationale**: Holdings and positions are separate grids with different economic
semantics. Holdings day P&L is purely mark-to-market (no expiry concept); positions
may carry F&O overlay with expiry P&L and time-value components. Segregating the
columns prevents confusion and keeps the interface clean (no blank cells mixed into
positions data).

---

## 31. Tab-Return SSE Reconnect

The `quoteStream.js` module now registers a permanent `visibilitychange` listener
in `startQuoteStream()` that automatically restarts the SSE connection when the
browser tab becomes visible after being backgrounded (tab switch away and back).

### Problem addressed

When an operator switches to a different browser tab during market hours and then
returns to RamboQuant, the SSE WebSocket connection for symbol LTP ticks may have
been suspended by the browser or closed by the server (idle timeout). The LTP cells
on MarketPulse grids, derivatives Snapshot grids, and Nav surfaces would freeze at
the last-known price until the next scheduled data poll (5–30s depending on the surface).
This creates a perception of stale data and lost real-time visibility.

### Implementation

**Listener registration** (in `startQuoteStream()`):
```javascript
// Permanent visibilitychange listener for tab-return reconnect
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && !_streamAborted) {
    console.log('[SSE reconnect] Tab returned to focus; restarting stream');
    restartQuoteStream();
  }
});
```

**Reconnect flow**:
1. Operator switches to another tab → browser may pause/close SSE connection
2. Operator returns to RamboQuant tab → `document.hidden === false` fires event
3. Event listener calls `restartQuoteStream()` immediately
4. `restartQuoteStream()` aborts current stream (if any) and starts a fresh one
5. Fresh SSE connection subscribes to the current symbol universe
6. LTP ticks resume flowing within ~100ms; grids re-animate

**Error handling**:
- If `_streamAborted === true` (user intentionally closed stream), listener skips reconnect
- If reconnect fails (network error), the error is logged; regular polling continues
  as fallback; user can manually refresh if needed

### Impact

- **Real-time LTP visibility** preserved across tab switches
- **No operator action required** — automatic and transparent
- **Fallback graceful** — if reconnect fails, regular 5-30s polling continues
- **No double connections** — guard `!_streamAborted` ensures user-close is respected

---

## 31.1 Tick Staleness Indicator

Operator-visible signal that live LTP ticks have stopped while NSE or MCX is open. Renders as an
amber `TICKS STALE@HH:MM` badge in [RefreshButton.svelte](../../frontend/src/lib/RefreshButton.svelte)
(the `HH:MM` is the IST time of the last live tick) plus one toast per staleness episode.

This is a different failure from the two neighbouring signals:
- **§31 tab-return reconnect** covers a *dropped* SSE connection. Here the SSE connection stays up
  and heartbeats keep flowing, so no reconnect happens.
- **§13 `STALE@HH:MM` account badge** is the per-account broker circuit-breaker state, rendered on
  the Positions account column. It says nothing about the tick path.

The 2026-10 incident that motivated this was a backend local tick forwarder that went silent for
hours while the SSE heartbeats kept flowing. The backend half of the fix is in
[BROKER_SPEC §7](BROKER_SPEC.md#7-kiteticker--mmap-pipeline) and §9.1, where the watchdog heals the
poller within 30 s. This section covers only the browser-side signal.

### Signal source

- `lastLiveTickAt` in [quoteStream.js](../../frontend/src/lib/data/quoteStream.js) advances only on
  a real SSE `tick` or `snapshot` event carrying a valid LTP.
- Heartbeats do not advance it, and neither do background book-poller batches (positions, holdings,
  funds). Those write through a separate path.
- Deliberately not `symbolTickCount` (symbolStore). That counter bumps on poller batches too, so it
  would never go quiet during this failure.

### Thresholds and gating

| Parameter | Value | Source |
|---|---|---|
| Stale threshold | 75 s with no live tick | `TICK_STALE_MS` in `tickStaleness.svelte.js` |
| Check cadence | every 5 s (`visibleInterval`) | `tickStaleness.svelte.js` |
| Market gate | `isNseOpen() \|\| isMcxOpen()` | same helpers `RefreshButton` uses |
| Test override | `window.__rbq_tickStaleMs` (set via `addInitScript`) | Playwright only |

The badge and toast only apply while a segment is open. A quiet but correct closed market never
shows them.

### Display and toast

- Badge text: `TICKS STALE@HH:MM`. Tooltip: `Live ticks stale — last update HH:MM IST`.
- The `HH:MM` is captured once, when the stale state flips on. It does not re-render every check.
- Toast: `Live ticks stale — no updates 75s+` (8 s). It fires once per staleness episode.
- The badge clears as soon as a live tick resumes.

### Episode rules

- The toast re-arms only when a genuine new live tick lands.
- Market close hides the badge but does not re-arm the toast. A dead stream that reappears after
  the next open is the same episode and does not produce a second toast.

### Lifecycle and scope

- `startTickStalenessWatch()` is a singleton and idempotent. Every mounted `RefreshButton` calls it,
  so exactly one checker runs.
- `RefreshButton` is mounted on many `(algo)` pages, including `/pulse`. The badge is app-wide, not
  MarketPulse-only.

### Invariants

- The staleness signal comes only from the SSE tick path. Never feed it from poll-driven writes,
  or a dead bridge will look healthy.
- The badge never shows while both segments are closed.

**Test**: `frontend/e2e/tick_staleness_indicator.spec.js`.

---

## 32. Known Defects

See `PULSE_SPEC.md §9 Known Defects` section (BD1–BD4 fixed in `b1d7654c`, D1–D4 fixed in `b6e52b2a`).

### Open items from 2026-07-11 audit:
- **BR1**: Movers excluded from `_sparkline_universe_symbols` — cold-restart gap for mover sparklines
- **B-R1**: `get_historical_brokers()[0]` can return rate-limited Kite (acceptable — Tier 4 handles empty)
- **Complexity**: MarketPulse.svelte, quote.py, daily_snapshot.py — hotspots identified, refactor pending

---

## Change log

| Date | Change |
|---|---|
| 2026-07-11 | v1.0 initial spec from codebase audit |
| 2026-07-11 | v1.1 added DB-first policy (§5), snapshot preservation (§6), self-healing cycle (§7); BD1–BD4 + D1–D4 fixed |
| 2026-07-11 | v1.2 added §11–24 comprehensive component + data-layer expansion (pulseUnified, buckets, columns, context menu, watchlist, account-select, cache, closed-hours, card controls) |
| 2026-07-13 | §17 EXP formula: documented partial-close `realised` field in open-leg formula; closed-leg (qty=0) now included; per-leg helper `_legExpPnlDisplay` for Legs grid display |
| 2026-07-14 | Bucket labels and order-modal close button restored after Svelte 4→5 snippet migration (behavioral parity) |
| 2026-07-24 | §17 closed-leg P&L fallback fix (90d3735f): `_legsExpPnlTotal` and `_legExpPnlDisplay` now use `realised \|\| pnl \|\| 0` to handle Kite's expiry settlement behavior (P&L in `pnl` field when `realised=0`); Legs TOTAL row now matches sum of individual legs |
| 2026-07-24 | §24 refresh timestamp accuracy fix (c0ce46be): `loadPositions()` on derivatives page now calls `lastRefreshAt.set(Date.now())` on success, advancing timestamp on every 30s poll cycle instead of freezing at last manual-click |
| 2026-07-24 | §17 `_expiryPnlOffset` fix (71f91aa0): closed legs (qty===0) now use `c.realised \|\| c.pnl \|\| 0` instead of `c.realised \|\| 0` alone; for options settled at expiry, Kite returns `realised=0` with P&L in `pnl` field; open legs still use `c.realised` only to avoid double-counting unrealised MTM; payoff chart expiry curve now shifts to reflect settlement P&L |
| 2026-07-24 | Derivatives page polling fix (7ed72480): `loadPositions()` switched from `marketAwareInterval` to `visibleInterval` (30s cadence, continues after market close); EOD broker settlement data now picked up after 23:30 IST; `loadStrategy` and `loadUnderlyingQuotes` remain on `marketAwareInterval` |
| 2026-07-24 | §17 equity candidate expiry P&L display fix (023583f9): `_equityLinearLegs` entries now carry a `key` property; `_eqExpPnlByKey` derived maps each equity candidate key to its beta-adjusted linear expiry P&L at live spot; `_legExpPnlDisplay` now handles `'eq'` candidates returning `_eqExpPnlByKey[enKey(c)] ?? null`; `_legsExpPnlTotal` now single-pass over all candidates calling `_legExpPnlDisplay`, guaranteeing `sum(per-leg rows) == TOTAL` for all candidate types including equity and proxy hedges |
| 2026-07-26 | §17.1 payoff chart spot price resolution (63262b94): `liveSpot` derived now includes `candidatePositions[*].underlying_ltp` (backend-stamped in positions.py Pass 3) as step 3 in resolution chain, before batchQuote fallback; eliminates "Resolving spot…" during SSE warmup |
| 2026-07-27 | v1.3 Expiry re-scan + positions cleanup (commits cbbe0f23, 21d1656a): §4.4 positions/holdings now notes off-hours snapshot includes `AND qty != 0` guard (flat/expired excluded) and runs orphan cleanup (same-day + prior-day, 7-day scope). §7 added expiry-day auto-close agent status change (now active by default) with re-scan loop (every 30 min until 15:25 IST, catches newly-ITM positions). |
| 2026-07-28 | v1.4 Snapshot intraday-closed position inclusion (commits cef00739, 5ac11f56): §4.4 positions/holdings updated — off-hours snapshot filter refined from `AND qty != 0` to `AND (qty != 0 OR date = :today_ist)`. Intraday closed positions (qty=0, date=today IST) now appear in snapshot with 'closed' chip + opacity:0.45 in derivatives legs grid; prior-session closed excluded. §23 Closed-Hours Snapshot Behavior expanded with detailed off-hours position snapshot filter explanation. Frontend `buildCleanLegs()` filters qty===0 from payoff POST (strategy analytics unchanged); legs grid shows closed legs for intraday history only. |
| 2026-07-29 | §4.4 Derivatives Legs Grid candidate filtering (commit 9becba9f): F&O positions skip missing instruments (expired, not in master), equity holdings and proxy hedges skip qty=0, draft positions skip missing instruments. §17 Expiry-close analysis: qty=0 (closed) positions now always excluded from `annotateOptionCandidates` regardless of expiry filter — prevents false amber "Exp close" badge counts from stale closed legs leaking into `computeExpiryBands`. |
| 2026-08-07 | §4.4 Short position day P&L fix (commit 1769cffc): `baseDayPnlForPosition` overnight quantity guard corrected from `oq > 0` to `oq !== 0`. Short MCX positions (oq < 0) now receive the `day_change_val` fast-path and Case 4 stale-close guard during the 23:30–09:00 IST window. Previously, shorts would return an unguarded formula result, causing catastrophic ₹5,00,000+ day-P&L overstatement when `close_price=0` (broker stale data between sessions). |
| 2026-08-08 | v1.3 Snapshot day P&L recomputation + prev_batch 7-day lookback (commit TBD): §4.4 + §23 updated — `_positions_snapshot()` CTE `prev_batch` now includes 7-day lookback window (`db.captured_at >= lb.max_at - INTERVAL '7 days'`) before the time-of-day filter to handle multi-day holiday gaps and MCX's 23:30 IST close-to-open window. Row loop recomputes `day_change_val = (ltp − prev_ltp) × qty` from frozen prior-session LTP instead of trusting broker's mutable `day_pnl` field. Holdings snapshot similarly recomputes from write-once `previous_close` instead of zeroed `day_pnl`. NavStrip P and Pulse grids now show correct day P&L immediately after settlement without stale-price errors. |
| 2026-08-09 | v1.4 Holdings snapshot prev_batch CTE + MCX lot-scale day P&L (commit TBD): §4.4 updated — `_HOLDINGS_SNAPSHOT_SQL` now includes `prev_batch` CTE (same pattern as positions) finding most-recent prior-day LTP per (account, symbol) within 7-day lookback. `_build_holding_row_from_snapshot()` computes `day_change_val = (ltp - prev_ltp) × qty` when `prev_ltp > 0`, matching positions closed-hours pattern. Holdings day P&L during closed hours now derived from price diff, not stale stored value. Fallback to `(ltp - previous_close) × qty` when `prev_ltp` unavailable/zero. Related: MCX day_pnl lot-scale fix in BROKER_SPEC.md §7.3 — `_snap_compute_day_pnl()` now scales intraday quantities by lot_size before formula evaluation, fixing brand-new MCX positions showing day_pnl off by 100× on first snapshot. |
| 2026-08-11 | v1.5 Positions close-price priority fix: §4.4 updated — `build_row_from_snapshot_raw` now prefers `previous_close` (frozen settlement) over `prev_ltp` (recent batch LTP) for `computed_day_pnl`, fixing positions showing day_change_val ≈ 0 after market close when daily_book had multiple intraday captures. Frontend: `_tickBookPollers()` now includes `pulseHoldingsStore.load()` so NavStrip H:1 stays in sync with Pulse Holdings TOTAL during closed hours. |
| 2026-08-13 | v1.5 Position day P&L store + timer rationalization: §7 updated — MarketPulse reduced from 22 active timers across 7 cadences to 17 timers across 4 cadences (5s book poller, 30s quotes/movers/sparklines, 60s settings audit, tick-driven SSE). §11.1 new subsection documents `positionsDayPnlStore.svelte.js` module-level singleton (SSOT for live day P&L); exports `{ total, byKey }` at 4Hz throttle; consumed by PositionStrip P pill, MarketPulse grid cells, and Dashboard hero. `mergePositionRows` calls `livePositionDayPnl(ctx)` with `marketOpen: true` unconditionally, preferring snap LTP from `symbolStore` over `liveQ` LTP. |
| 2026-08-14 | v1.7 Order-pair feature + orphan position tracking (commit 6f374a1a): §4.4 PositionRow added `is_orphan: bool` (True when no open AlgoOrder matches position's account/tradingsymbol) and `pair_group_key: str\|None` (shared root AlgoOrder ID for parent-child linked positions). §15 Row Grouping expanded — `postSortRows` callback now keeps paired positions (same `pair_group_key`) adjacent regardless of column sort. §14 Column Definitions added orphan badge documentation (coral "O" badge when `is_orphan=true` shown in symbol column). Frontend MarketPulse position rows show orphan badge; dangling child orders in ChaseCard show "O" chip. New `OrderPairModal.svelte` accessible from Pulse positions/legs headers; fetches recent orders, links parent + unlinked-child pickers, calls `POST /api/orders/pair` endpoint on submit. |
| 2026-08-14 | v1.6 Snapshot WHERE NULL fix + holdings day P&L store (commit 43771b98): §4.4 Positions & Holdings updated — `_positions_snapshot()` WHERE filter fixed from `AND db.ltp IS NOT NULL AND db.ltp > 0` to `AND (db.ltp IS NULL OR NOT (db.ltp = 0 ...))` to include NULL LTP rows captured during mid-session NSE passes (prevents grid blanks when broker quote fails). `_override_stale_close_from_snapshot` cutoff extended from 00:00 IST to 08:00 IST — MCX post-midnight snapshots (00:00–08:00 IST) now included in stale-close override for continuous Day P&L visibility. Added §11.2 Holdings Day P&L SSOT (`holdingsDayPnlStore.svelte.js`, Aug 2026) documenting module-level singleton exporting `{ total, byKey }` at 5s live / 30min closed cadence; consumed by PositionStrip H pill, MarketPulse grid, and Dashboard. |
| 2026-08-16 | v1.8 Position state column + derivatives grid improvements (commit e6656b7e): §13 Holdings grid updated — St (pos_state) column filtered out of holdings (visible only in positions grid); Lots column repositioned immediately before Invested. §14 added pos_state cellRenderer fallback documentation — renders '○' for any row with `qty_pos !== undefined` even if enrichment fields missing. §17.2 (renamed from 17.4) new subsection documents Candidate Leg Row DOM order: checkbox now renders BEFORE St cell for better accessibility; `underlyingOptionsForPicker` Tier 1/2 now sort by position-count descending (then alphabetical) instead of purely alphabetical. PerformancePage St column hidden via `hide: true`. |
| 2026-08-16 | v1.9 St column fallback + derivatives column order + Groww day P&L (commits 0e0a3a78, b424077d): §14 Position state renderer updated — fallback field corrected from `qty_pos !== undefined` to `quantity !== undefined` (every position row carries `quantity` so '○' appears for all data rows); CandidateLegRow updated with same fallback. §13 Derivatives column order now matches positions for common fields: `St → sym → lots → ltp → avg → day_pnl → close → pnl → qty → account → exp_pnl`. Holdings Lots column confirmed positioned before Invested. §4.4 Broker-specific notes added — Groww `_normalise_positions()` pre-computes `day_change_val = (ltp - close) × qty` (guarded: ltp > 0, close > 0, qty ≠ 0) to resolve Groww Day P&L showing 0 on cold-cache page load (Groww API omits this field). |
| 2026-08-16 | v2.0 St column heading + orphan display (commit 7b8d432c): §14 Position state (St) column renderer updated — now displays visible heading "St" (was empty `<span>`); fallback rendering for unmatched positions now unconditional (returns `'○'` for any row with `quantity !== undefined`, no pair group, no GTT); removes fragile fallback complexity. CandidateLegRow.svelte checkbox-before-St DOM order confirmed. St column always visible in positions grid, filtered out of holdings grid. §13 Confirms Holdings Lots column positioned immediately before Invested for UX flow. |
| 2026-08-18 | v2.1 Day P&L correctness fixes (commit ed63b9fe): §4.4 Flat row hygiene narrowed — `_apply_flat_row_hygiene` mask now `(quantity == 0) AND (overnight_quantity == 0)` (pure intraday round-trips only), preserving backstop `day_change_val` for closed overnight futures (qty=0, oq>0). Previous broad mask `(quantity == 0)` was undoing Case 3 `apply_day_change_backstop` results. §13 Derivatives day P&L fix — `candidatesDayPnl` SSE delta now gates to fallback-only (when `_dayPnlForLeg` returns baseline due to `oq=0` or no valid SSE ltp or `close=0` or `qty=0`), preventing double-counting of live tick moves for overnight legs where `_dayPnlForLeg` already includes full `(liveLtp − close)` from SSE data. |
| 2026-08-20 | v1.6 Holdings live-path previous_close fix (commit 75a335f7): §4.4 Holdings updated — `_override_stale_close_for_holdings` now queries `COALESCE(daily_book.previous_close, daily_book.ltp)` as the reference close price and writes `previous_close` to ALL holding rows in raw DataFrame; `HoldingRow` schema now includes `previous_close: float`. Frontend `holdingsDayPnlStore.svelte.js` and `pulseUnified.js` now prefer `h.previous_close` (frozen COALESCE from daily_book) over `h.close_price` (Kite's mutable field). Backend `apply_day_change_backstop()` now called for holdings (same as positions) to handle NSE settlement case where `close_price == ltp` and `day_change_val` stales to 0. Fixes H slot showing 0 after NSE settlement when guardian formula falls back to stale `day_change_val`. |
| 2026-08-20 | v1.7 Positions previous_close fix + funds closed-hours gate (commits 2fb8ca14, 17da604a): §4.4 Positions updated — `_override_stale_close_from_snapshot()` in positions.py now queries `COALESCE(daily_book.previous_close, daily_book.ltp)` as the reference close price and writes `previous_close` to ALL matched rows; `PositionRow` schema now includes `previous_close: float` (mirrors holdings). Frontend `positionsDayPnlStore.svelte.js`, `pulseUnified.js`, and `nav.js` now prefer `p.previous_close` (frozen COALESCE from daily_book) over `p.close_price` (Kite's mutable field), eliminating positions day P&L zeroing at NSE settlement (matches holdings fix 75a335f7). §2 / §9 Funds route: `/api/funds` and `_fetch_funds_phase()` in nav.py now gate with `closed_hours_or_broker()` pattern — when both market segments closed and cache warm, returns cached value without calling broker, eliminating stale pre-settlement margin/cash data during W3 (NSE-closed + MCX-open) and W4 (both closed) windows. Adds 5-window edge-case test coverage (W1–W5) for positions, holdings, cash, margin completeness. |
| 2026-08-21 | v1.8 Snapshot gate + funds fallback + holdings day P&L guards (commit d86099fe): §4.4 Positions updated — `skip_ltp` flag now only bypasses gate when market is open (`_any_segment_open()=True`); off-market routes always respect snapshot fallback via `closed_hours_or_broker()`, preventing live-broker calls that return stale 0s at post-settlement. `fresh=True` continues to bypass all gates (operator-explicit). §4.4 Funds off-market behavior updated — `/api/funds` and background `_fetch_funds_phase()` now use `closed_hours_or_broker(fallback_to_snapshot_on_broker_error=True)` to serve cached value when broker returns zeros off-market instead of refreshing from stale broker state. §11.2 Holdings day P&L guards documented in `mergeHoldingRows` — three guards added: `holdClose === 0` (prevents value-formula when close missing), `holdClose === holdAvg` (prevents lifetime-P&L confusion), post-settlement guard `|ltp − close| > 0.005` (at settlement convergence, fallback to day_change_val instead of computing zero). Fixes holdings H slot showing 0 post-settlement and ensures day P&L snapshot path parity across all surfaces (Pulse, NavStrip, Dashboard). |
| 2026-08-23 | v1.9 Background perf task close-override + holdings store consistency (TBD): §11.2 Holdings Day P&L SSOT documented — `_perf_fetch_all_broker_data()` background task now calls `_override_stale_close_for_holdings()` and `_override_stale_close_from_snapshot()` after threadpool fetch, then rebuilds summaries via `_rebuild_holdings_summary()` / `_rebuild_positions_summary()`. NavStrip P/H values now consistent with HTTP route values (both use frozen `previous_close`-based formula). `holdingsDayPnlStore.byAccount['TOTAL']` now returns `_pulseTotal` when pulse is active, eliminating headline mismatch. Dashboard `_holdingsSummary`, `_todayPnl`, `_holdingsFor` now uniformly use `(ltp - previous_close) × qty` formula (guarded by `previous_close > 0`). Pulse `mergeHoldingRows()` and background task both compute day P&L using frozen reference price, achieving parity across all surfaces. |
| 2026-09-07 | v1.10 Derivatives overlay day P&L SSOT convergence (commit 346a26dd): §13 Day P&L recompute updated — `candidatesDayPnl` in derivatives overlay now calls `livePositionDayPnl()` (SSOT from `$lib/data/nav`) for each candidate position leg, matching the formula used by `positionsDayPnlStore` (NavStrip P1) and Pulse grids. Per-root day P&L sums in overlay now correctly converge to `positionsDayPnlStore.total`. `_dayPnlForLeg` helper retained for `_legExpPnlDisplay`, flash updates, and per-root `_expPnlByRootMap` aggregation (legacy callers unchanged). |
| 2026-09-07 | v1.11 Derivatives overlay store-lookup SSOT refinement (commit 202ecd93): §13 Day P&L recompute refined — `candidatesDayPnl` now reads directly from `positionsDayPnlStore.byKey[sym]` (F&O/equity positions) and `holdingsDayPnlStore.byKey[sym]` (equity holdings) instead of calling `livePositionDayPnl()`, with symbol deduplication via `seen` Set; returns `null` when no enabled legs exist (previously `0`). OptionsPayoff DAY P&L row guard updated from `{#if dayPnl != null && dayPnl !== 0}` to `{#if dayPnl != null}`, showing ₹0 during poll-gap windows instead of disappearing. Overlay day P&L now guaranteed identical to NavStrip P1 and Pulse positions TOTAL. |
| 2026-09-08 | v1.12 Derivatives overlay stale-while-revalidating cache for candidatesDayPnl (commit 593a5e25): §13 Day P&L recompute reverted from `positionsDayPnlStore.byKey[sym]` lookup back to `_dayPnlForLeg(c, null)` per-candidate computation. Root cause: `positionsDayPnlStore.byKey` returns `_pulseByKey ?? _store.byKey`; `_pulseByKey` (set by MarketPulse from positions page) can exclude MCX futures (CRUDEOIL, GOLDM) that are closed/filtered, causing byKey[sym] to return undefined→0 for those symbols. Added `_lastCandidatesDayPnl` stale-while-revalidating cache — when `candidatePositions` briefly empties during the 5-second poll refresh, the last non-null day P&L is returned instead of null, preventing the day P&L row in OptionsPayoff from flashing away during poll gaps. |
| 2026-09-10 | v1.13 Derivatives page reactive chain improvements (commit 16c8e44f + 91cccd02): Critical fixes for symbol-switch stalls, market-transition quote stalls, and hibernation strategy wipe. Four reactive-chain bug fixes: (A) **Symbol-switch stale stub** — `_clientPayoffStub` was reading `selectedUnderlying` inside `untrack()` so symbol changes never triggered re-derive; fix: capture `const _sel = selectedUnderlying` before `untrack()`. (B) **Market-close quote stall** — `liveSpot` and `_clientPayoffStub` gated `_quoteGeneration` counter via `if (!isMarketOpen())`, so batchQuote completions dropped from dependency set during hours; fix: unconditionally track counter always. (C) **legs-driven loadStrategy effect** — on symbol switch, `loadStrategy()` fired before legs updated (Svelte 5 declaration order); fix: added new effect after legs that fires strategy refetch with guard to skip when strategy already matches. (D) **Strategy wipe on hibernation** — `loadStrategy()` fired before `loadPositions()` on page show, using qty=0 legs; fix: added `_positionsRefreshedAt` freshness check, only wipe if positions stale >30s. Eight data-sync improvements: (1) positions `$effect` re-runs F&O transform on 5s book-poller, per-row P&L updates within 5s. (2–5) `_quoteGeneration` counter always tracked; quotes fetched continuously via `visibleInterval` with throttle; seeded at `loadPositions()` end. (6) `_snapshotTotalDay` uses `livePositionDayPnl()` SSOT via `getSnapshot` at 4Hz, matches NavStrip P1. (7) CandidateLegRow LTP reads `getSnapshot` first (4Hz SSE-reactive). (8) TOTAL row label clarified. Impact: symbol switches update payoff chart immediately; market-open/close quote refreshes trigger chart re-render; hibernation exit preserves strategy. All Snapshot data within 5s cycle; payoff chart + day-P&L TOTAL synchronized across page, MarketPulse, NavStrip. |
| 2026-09-10 | v1.14 Underlying picker auto-select + Snapshot TOTAL day P&L formula (TBD): §13.2 new subsection documents underlying picker auto-select: all six tiers now carry `qtySum` field (Tier 1–2 = actual position qty, Tiers 3–6 = 0); on cold load, `_autoSelectDone` gate fires once when `_positionsLoaded` first true, promoting to first active underlying (qtySum > 0) if current selection has qtySum = 0; after promote, subsequent 5s refreshes do NOT re-promote, allowing manual inactive selection. Initial picker selection now prefers `firstActive` over `opts[0]`. §13.3 new subsection documents Snapshot TOTAL day P&L formula: `_snapshotTotalDay = Object.values(_dayPnlByRootMap).reduce((a, b) => a + b, 0)` (sum of per-row values) instead of applying `livePositionDayPnl` to raw positions (which included `prev_settlement_pnl`). Eliminates ±54k divergence on MCX FUT positions where prior formula conflated settled P&L with intraday P&L. New formula is symmetric with `_snapshotTotalPnl` and `_snapshotTotalExp` — TOTAL = sum of rows by construction. |
| 2026-09-14 | v1.15 positionsDerivedStore unification (TBD): §13 Right-grid column definitions updated — Day P&L column now reads from `positionsDerivedStore.byKey[sym].day_pnl` (5s cadence, replaces `setFromPulse`). Two new columns added after P&L: **Exp P&L** (78px, F&O only, reads `positionsDerivedStore.byKey[sym].exp_pnl`) and **Extrinsic** (78px, F&O only, `exp_pnl - (ltp - avg) × qty`, zero for closed/equity). §13 Day P&L recompute section updated — store computes on 5s book-poll + immediate postback fill; replaces legacy `setFromPulse()` with unified store read across all consumers (NavStrip, Pulse grids, derivatives page). Per-leg Day P&L rescue path updated — uses store-driven refresh instead of Pulse-page-dependency. §13.1 Per-leg Day P&L section reworded to reflect store-driven MCX settlement stability and fallback behavior. All Pulse surfaces now converge on single `positionsDerivedStore` SSOT for day P&L and exp P&L metrics; 5s cadence + immediate fills eliminate cross-page divergence. Related: NAVSTRIP_SPEC updated §1 P:1 and P:3 slots, new §1.4 "Positions Derived Store" subsection documenting module design, cadence, data flow, and consumers. |
| 2026-09-14 | v1.15 positionsDerivedStore unification (TBD): §13 Right-grid column definitions updated — Day P&L column now reads from `positionsDerivedStore.byKey[sym].day_pnl` (5s cadence, replaces `setFromPulse`). Two new columns added after P&L: **Exp P&L** (78px, F&O only, reads `positionsDerivedStore.byKey[sym].exp_pnl`) and **Extrinsic** (78px, F&O only, `exp_pnl - (ltp - avg) × qty`, zero for closed/equity). §13 Day P&L recompute section updated — store computes on 5s book-poll + immediate postback fill; replaces legacy `setFromPulse()` with unified store read across all consumers (NavStrip, Pulse grids, derivatives page). Per-leg Day P&L rescue path updated — uses store-driven refresh instead of Pulse-page-dependency. §13.1 Per-leg Day P&L section reworded to reflect store-driven MCX settlement stability and fallback behavior. All Pulse surfaces now converge on single `positionsDerivedStore` SSOT for day P&L and exp P&L metrics; 5s cadence + immediate fills eliminate cross-page divergence. Related: NAVSTRIP_SPEC updated §1 P:1 and P:3 slots, new §1.4 "Positions Derived Store" subsection documenting module design, cadence, data flow, and consumers. |
| 2026-09-15 | v1.16 CSS tokens + LTP/day% text flash + Exp P&L scoping + tab-reconnect (commit 562c1a4b): (1) **§28 CSS Directional Flash Tokens** — new section documents canonical tokens (`--algo-green`, `--algo-red`, `--algo-dim`, `--algo-green-flash`, `--algo-red-flash`, `--algo-green-cascade`, `--algo-red-cascade`, `--algo-green-pnl-bg`, `--algo-red-pnl-bg`) for directional colors + animations. All cell color classes (`cell-pos/neg/flat`, `mp-pnl-cell`) now reference tokens instead of hardcoded hex. Palette updates now mechanical. (2) **§29 LTP & Spot & Day % Text-Color Flash** — new section documents new animation pair (`.ltp-tc-flash-up/down`, 500ms) for LTP, spot, and day%-change cells. Text color animates from `--algo-green-text` / `--algo-red-text` back to `inherit`. Applied to: LTP cells (all grids), spot price (derivatives), `change_pct` (left grid), `day_pnl_pct` (right grids). Reference price comparison: LTP vs `prev_close`, day% vs 0. SSE-driven (sub-second) + poll-cycle triggered (5–30s cadence). (3) **§30 Holdings & Positions Exp P&L Column Scoping** — new section documents Exp P&L / Extrinsic columns now scoped to **positions grid only**. Holdings rows return null, render "—". Rationale: holdings are long-term equity without derivatives overlay; no expiry value. Positions grid totals row sums Exp P&L across all F&O legs; holdings totals row omits. (4) **§31 Tab-Return SSE Reconnect** — new section documents permanent `visibilitychange` listener in `quoteStream.js:startQuoteStream()`. When browser tab returns to focus, listener calls `restartQuoteStream()` immediately. LTP ticks resume flowing within ~100ms; preserves real-time visibility across tab switches. Graceful fallback to polling if reconnect fails. Impact: all changes ship in commit 562c1a4b (CSS token consolidation, text-color flash intro, Exp P&L column scoping, SSE reconnect) with no behavior breaking changes — purely visual + UX refinement. |
| 2026-09-18 | v1.17 Column width reductions + direction borders + derivatives tick flash (commit 307a8c5a): (1) **§13.9 Column Width Reductions** — new subsection documents numeric column width optimizations across all Pulse grids (Positions, Holdings, Pinned, Watchlist, Winners, Losers, Derivatives): Day P&L 78→58px, P&L 78→58px, Exp P&L 90→68px, Extrinsic 90→68px, derivatives St 38→28px. Rationale: compact `aggCompact` notation + mobile/narrow-screen scrolling reduction. (2) **§14 Direction border indicator** — extension documents right-edge colored border (signal long/short direction) now uniform across ALL Pulse grids: Positions/Holdings (existing `pos-long`/`pos-short` row classes → `ag-col-sym::after`), Pinned/Watchlist/Winners/Losers (new `chg-up`/`chg-down` cell classes → `ag-col-sym-left::after`), Derivatives Legs (existing `cand-sym-acct::after`), Derivatives Snapshot (new `byund-dir-long`/`byund-dir-short` → `byund-und::after`). All use canonical `--algo-green` / `--algo-red` tokens. (3) **§17.8 Derivatives Tick Flash** — new subsection (renumbered 17.9 for liveSnap) documents tick-flash extension to derivatives surfaces: Derivatives Legs LTP now carries dual flash classes (`:ltp` background + `:chg` text-color on tick), Derivatives Snapshot Day P&L cell flashes on `${underlying}:day_w` SSE ticks, Payoff Overlay Spot + Day P&L both animate (background + text-color). Impact: unified directional flash feedback across MarketPulse + derivatives pages; operators see consistent real-time visual language for price/P&L movement. |
| 2026-09-18 | v1.18 Chg% right-border separator + derivatives legs chg% column + payoff legend update (commit 6310d70f): (1) **§14 Chg% right-border separator** — new subsection documents inset right-border CSS class `chg-right-sep` on chg% column across all grids (left: Pinned/Watchlist/Winners/Losers; right: Holdings). Holdings Lots column `lots-left-sep` retained when `qty_hold` defined. Derivatives Snapshot grid chg% span receives `byund-chg-sep` class. Separator marks semantic boundary between "market movement" (LTP/Chg%/day%) and "portfolio P&L" columns. (2) **§17.4a Derivatives Legs dedicated Chg% column** — new subsection documents new column after LTP displaying intraday change% = `(ltp − prev_close) / prev_close × 100`, falls back to `c.change_pct`. Width 56px, right-aligned, directional text color. CSS class `cand-chg-sep` marks right-border separator. Flash class `leg:${k}:chg` subscribed in `tickBus`; fires text-color flash (`.ltp-tc-flash-up/down`) on every 4Hz SSE tick. (3) **§17.4b Legs totals row styling** — new subsection documents removal of per-cell green/red backgrounds (`cand-pnl.cell-pos/neg`) from TOTAL row; amber container background now sole visual marker. Directional text colors retained for numeric columns. Rationale: simplifies visual hierarchy, eliminates color noise. (4) **§17.3 Payoff chart legend labels** — updated from "P&L" / "Exp P&L" to "Day P&L" / "Exp Val", clarifying curve semantics: solid amber curve = today's market-to-market P&L, dashed blue curve = expiry P&L if spot freezes at current level. Impact: operators see consistent terminology across derivatives page, MarketPulse legend tooltips, and payoff overlay. |
| 2026-09-21 | v1.19 MarketPulse ▲/▼ group ordering + Case 3 day P&L fix (commit 951c7b2e): (1) **§15 Row Grouping (postSortGroups)** — new subsection "Manual group order override" documents `groupOrder` rank map populated when operator clicks ▲/▼ on movers. Groups with assigned ranks sort by rank value (lower=higher), no-rank groups follow alphabetically. Affects positions/holdings/watchlist grid row order. Movers grid unaffected (|change_pct| sort priority). Operator-curated ranking persists across reloads. (2) **§4.4 Flat row hygiene + §17.0 new subsection** — updated to document three canonical Day P&L cases. Case 3 (closed intraday, oq=0 qty=0 pnl≠0) now shows realised P&L instead of 0. Hygiene (commit ed63b9fe) only zeroes `day_change_val` when `abs(pnl) < 0.005` (break-even). When realised gain/loss exists (pnl ≥ 0.005), `day_change_val` preserved. Fixes same-day close positions showing ₹0 instead of actual P&L. Impact: Pulse positions grid, Derivatives Legs grid (CandidateLegRow), NavStrip P pill, Dashboard show correct realised P&L for round-trip closes. |
| 2026-09-22 | v1.20 Visual polish fixes — sparkline borders + mobile row height + account stripe + symbol direction bars (commit 7ccb2e50): (1) **§18 Sparkline border parity** — LTP cells in gainers/losers right-grid now render `box-shadow: inset 1px 0 0 0 rgba(126,151,184,0.40)` (neutral slate) instead of `none`, matching pinned/watchlist left-grid visual weight and ensuring consistent column separation across all six grids. (2) **§14.5 Mobile row height configuration** — new subsection documents rowHeight set at ag-Grid JS level (`rowHeight: _isMobile ? 36 : 28`) for all Pulse grids, Dashboard mini-grids, NavBreakdown. Removed former CSS override (`:global(.ag-theme-algo .ag-row) { min-height: 36px }`), eliminating CSS–JS mismatch that caused visible horizontal gaps between rows on mobile (<720px). (3) **§14 Account column (trailing) styling** — account column now uses CSS class `ag-col-acct` + injected `--acct-stripe` property (3px left-border stripe) instead of text color, matching PerformancePage canonical treatment. (4) **§14 Symbol column direction bars** — left grids (Pinned, Watchlist, Winners, Losers) now have `cellClassRules: { chg-up, chg-down }` driven by `change_pct`, enabling 2px right-edge direction bar on all symbol cells via `ag-col-sym-left::after` pseudo-element. Plain `ag-col-sym-left` now has `position: relative` in app.css for proper pseudo-element positioning. Impact: unified visual polish across MarketPulse; mobile users see gap-free grids; column styling consistent across all surfaces. |
| 2026-09-22 | v1.21 Column border refinements + directional cell backgrounds (commit 516937c5): §14.6 new subsection documents four CSS-layer visual fixes. (1) **Symbol column right border (neutral state)** — `.ag-col-sym` and `.ag-col-sym-left` now have `border-right: 0 !important`; in neutral state no right edge displays, in directional state (chg-up/chg-down) only the 2px `::after` bar shows; sparkline column's amber left-boundary serves as separator. (2) **Account column left border removed** — `.ag-col-acct` now has `border-left: 0 !important`; all Pulse grids (MarketPulse, PerformancePage, NavBreakdown) have no left stripe; `--acct-stripe` variable preserved for future reuse. (3) **Underlying root symbol bar** — `row-und` rows (NIFTY, BANKNIFTY header rows in Snapshot/Positions grid) now display purple `::after` right-edge bar (`rgba(192,132,252,0.80)`) on `.ag-col-sym` cell, matching visual pattern of `row-pos-orphan` (amber) and `row-pos-paired` (cyan) leg rows. (4) **Legs and expiry-close directional backgrounds** — CandidateLegRow `.cand-sym-acct` now shows directional tints: `cand-row-long` → `rgba(74,222,128,0.10)` green for long, `cand-row-short` → `rgba(248,113,113,0.10)` red for short, `expiry-band-close` → `rgba(251,191,36,0.12)` amber for expiry-close (previously only 14% per-account color-mix). Impact: refined visual hierarchy across MarketPulse + derivatives admin pages; cleaner column borders, directional bars + backgrounds carry clearer semantic meaning; no functional changes, pure CSS refinement. |
| 2026-10-16 | v1.23 Position manual pinning + position-state badge SSOT (commit 09ec8c6f): (1) **§4.4 PositionRow schema** — added three new fields: `pin_group_key: str\|None` (operator-persisted manual pair linking via `position_pairs` table, formatted `"PIN{id}"`), `pair_group_key` clarified as **auto-detected** lot-waterfall link (ephemeral, recomputed per request), and `has_gtt: bool` (active GTT order attached). Position can carry both auto-paired and manually pinned states simultaneously. (2) **§14 Position state (St) column and badge rendering** — replaced hardcoded glyph with real priority-based badge system: GTT (green, text "GTT") > pinned (cyan+border, `PIN123`) > auto-paired (cyan, `P1`/`P2`) > orphan (amber, diamond glyph `◇︎`). New shared SSOT `positionStateBadge(row)` helper in `frontend/src/lib/data/positionStateBadge.js` consumed by MarketPulse Positions grid (`pulseColumns.js`) and Derivatives Legs grid (`CandidateLegRow.svelte`). Clicking badge opens `PositionPinPicker.svelte` to pin/unpin. (3) **§15 Pair-group sort restoration** — Derivatives Legs grid sort (`pairGroupSort.js:sortRowsByPairGroup()`) keyed on `${account}|${pair_group_key}` (auto-pair grouping only); manual pins (`pin_group_key`) do NOT participate in sort order. (4) **§19 Symbol Context Menu** — "Pair with…" (or "Unpin" if already pinned) entry added for positions rows; opens `PositionPinPicker.svelte` and routes to `POST /api/positions/pin` or `DELETE /api/positions/pin/{id}`. (5) **§4.4 expiryPnl.js whitelist** — fixed Legs grid data pipeline to allow `has_gtt`, `pin_group_key`, `pair_group_key`, `is_orphan` fields through to consumers (was stripping them, causing grid to render no badges). Tests: `backend/tests/test_positions_pin.py`, `frontend/e2e/position_pin_pairing.spec.js`, `frontend/src/lib/__tests__/data/positionStateBadge.test.js`. Impact: operators can now manually link related positions for persistent visual grouping; position state display unified across Pulse and derivatives pages with clear badge priority hierarchy. Invariant: chase/bracket/template_attach code deliberately does NOT consult `pin_group_key` or `pair_group_key` fields yet (deferred per architecture council); only AlgoOrder parent-linkage suppresses TP/template on child orders. |
| 2026-10-17 | v1.24 Lot-split display for multi-group position pairing (uncommitted, frontend-only): (1) **§4.4 `pair_group_key`** — documents the known backend gap where `_auto_pair_positions()` overwrites a row's pairing fields when it matches 2+ counterparties (only the last group survives); the frontend now re-derives the match via `splitPairedLots()` (`frontend/src/lib/data/lotPairSplit.js`) before display. (2) **§14 Lot-split display** — new subsection: a multi-group or partially matched position renders as one row per matched group (`P1`, `P2`, …, ranked by matched qty) plus an `Unmatched` row for any leftover, each piece distinguished by the existing St-column badge (cyan paired / amber orphan). Amount fields are pro-rated with the last piece taking the remainder, so totals and account rollups are unchanged. Pieces use composite row key `symbol::account::label` in `mergePositionRows()` (`pulseUnified.js`). Wired into MarketPulse Positions (`MarketPulse.svelte`) and Derivatives Legs (`derivatives/pageLoad.js:buildPagePositionRows()`, after `splitClosedReopened()`). `PerformancePage` intentionally not wired. Display-only fields `_isLotSplit` / `lot_piece_label`; `/api/positions` schema unchanged. Tests: `frontend/src/lib/__tests__/data/lotPairSplit.test.js`, `pulseUnified.test.js`, `pageLoad.test.js`, `frontend/e2e/position_lot_pair_split.spec.js`. |
| 2026-10-19 | v1.25 Tick staleness indicator (commit 7bf11fac): new §31.1 documents the `TICKS STALE@HH:MM` amber badge in `RefreshButton.svelte` and its one-per-episode 75 s toast. Signal is `lastLiveTickAt` (real SSE tick/snapshot only, not heartbeats or book-poller writes); gated to NSE-or-MCX open; checked every 5 s via `tickStaleness.svelte.js`. Badge is app-wide (every page mounting `RefreshButton`), not Pulse-only. §7 failure-modes table gains the API-side poller row (backend heal in BROKER_SPEC §9.1). Test: `frontend/e2e/tick_staleness_indicator.spec.js`. |
| 2026-10-20 | v1.26 Single arbitrated source per field (commits 9a983ca5, 8d6be90e, 5ea76387): new §11.3. Day P&L % denominator now reads backend `prev_close` only (`_prevCloseSsot`), never live-quote `row.close`; zero-prior-settlement rows fall back to cost basis instead of blanking. Underlying-anchor rows consolidate onto `_applyQuoteFields`; `_applyUnderlyingQuoteFields` deleted. Left-grid `change_pct` (raw symbol change) is unchanged and remains live-quote-sourced. |
| 2026-10-21 | v1.27 Draft positions UX round 2 (commit `d361bf9c`): §4.4.1 new subsection. Long-press (touch) / right-click (desktop) on a draft row replaces the per-row checkbox for bulk clear; the Clear button is hidden until a draft is selected, with a Cancel control beside it. OrderBook and LogPanel relabel draft `AlgoOrder` rows with a DRAFT pill and exclude them from every status chip. Derivatives payoff gains a per-underlying DRAFT ON/OFF toggle, gated through `_isLegEnabled`. |
| 2026-10-22 | v1.28 Draft sweep + unified context menu (commits `e8ca302b`, `85a275cd`): §4.4.1 amended. A draft surviving to the next trading-day 08:00 IST boundary after its creation is auto-cleared (no new UI). Long-press/right-click on a draft row no longer selects it directly — it opens the same unified `SymbolContextMenu.svelte` every other row type opens, with "Select for clear"/"Promote to real" as draft-only menu items. MarketPulse's separate hand-rolled context menu is removed; all six of its buckets now use the shared component. Also fixes the derivatives Legs grid's "No candidates" empty-state rendering shifted off the visible scroll viewport in fullscreen. |
| 2026-12-01 | v1.29 Legs grid closed-leg checkbox: §17.7a new. The dim on `cand-closed` rows now targets every direct child cell except the payoff checkbox (`.cand-pin-cb`), so a closed leg's checkbox reads as a live control. Visual only; payoff and TOTAL-row inclusion logic unchanged. Files: `frontend/src/routes/(algo)/admin/derivatives/CandidateLegRow.svelte`. |
| 2026-12-02 | v1.30 Real settlement-anchor contract supersedes front-month for a HELD GOLD/GOLDM/SILVER/SILVERM position, everywhere: §17.1 rewritten. Snapshot/NavStrip/Pulse now show the same real anchor contract the Payoff marker already used, for any held position — front-month is unchanged for an unheld/browsing root. New `PositionRow.underlying_anchor_contract` field; new shared resolver `resolveAnchorContractSpot()`/`pickHeldAnchorContract()`/`resolveDisplayUnderlyingTs()` (`resolveUnderlying.js`). Files: `backend/api/schemas.py`, `backend/api/routes/positions.py`, `backend/api/background.py`, `frontend/src/lib/data/resolveUnderlying.js`, `frontend/src/lib/data/underlyingSpotStore.svelte.js`, `frontend/src/lib/data/pulseLoad.js`, `frontend/src/lib/data/portfolioStore.svelte.js`, `frontend/src/lib/PositionStrip.svelte`, `frontend/src/routes/(algo)/admin/derivatives/+page.svelte`. |
| 2026-12-03 | v1.31 Model Price column, P&L-cluster reorder, closed F&O Qty/Lots fix: §13 Positions and Holdings column lists rewritten to the actual `mkRightColDefs()` order (the prior lists were stale and omitted Chg %, O/N Qty, Capt %, Open/Vol/OI). §14 `lotsForRow` description corrected. §17.10 new (Legs column order, Model price, closed-position Qty/Lots). Files: `frontend/src/lib/data/pulseColumns.js`, `frontend/src/lib/data/pulseUnified.js`, `frontend/src/lib/data/lotsForRow.js`, `frontend/src/lib/data/expiryPnl.js`, `frontend/src/routes/(algo)/admin/derivatives/+page.svelte`, `frontend/src/routes/(algo)/admin/derivatives/CandidateLegRow.svelte`, `backend/api/schemas.py`, `backend/api/routes/positions.py`. |
