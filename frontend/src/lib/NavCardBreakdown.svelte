<!--
  NavCardBreakdown — generic per-account breakdown popup for NavCard's
  FIRM NAV panel (public /performance page). Click-to-explain traceability
  for Day P&L / Realized / Unrealized: a per-account ag-Grid + a formula
  caption, matching the VISUAL FORMAT of NavStrip's own pill-click popup
  (PositionStrip.svelte's `.ps-breakdown-panel` + NavBreakdown.svelte's
  grid/caption chrome) — not a mounted instance of either, since
  NavBreakdown has no slot for a combined-leg breakdown and PositionStrip's
  popup is anchored to a fixed strip's click geometry, which doesn't apply
  to a card sitting in normal page flow.

  Deliberately GENERIC (kind-agnostic) — the caller (NavCard.svelte)
  supplies columns/rows/caption/title per popup; this component owns only
  the chrome: overlay, panel, header (title + CSV + close), scrollable
  body (ag-Grid + caption), Escape via the shared layerStack coordinator,
  backdrop-click-to-close, and `use:portal` so it renders outside
  NavCard's `.card-theme-cream` DOM subtree (same reason ChartModal —
  already mounted on this exact public page — portals its dark panel).

  Lazy-loaded by NavCard.svelte (dynamic `import()`) on first click, so
  ag-Grid never lands in the public page's initial bundle.

  Props:
    open         — whether the popup renders
    onClose      — () => void, called on Esc / backdrop click / × click
    theme        — 'cream' (public /performance, the .card-theme-cream
                   wrapper) or 'dark' (algo /dashboard embed). Chosen by
                   the caller (NavCard.svelte) from its own DOM ancestor
                   at click time — see that file's `_openBreakdown` for
                   why: this component is `use:portal`-ed to
                   `document.body`, which breaks CSS custom-property
                   inheritance from `.card-theme-cream`/`.card-theme-dark`
                   (those classes sit on an ancestor div that is no
                   longer an ancestor of the portaled node), so the
                   palette can't just be read via var() at render time —
                   it has to be resolved by the caller and passed in.
                   Defaults to 'dark' (the pre-2026-12-01 appearance) so
                   no other caller's look changes.
    title        — header title text
    caption      — formula footnote shown under the grid
    columns      — ag-Grid column defs (account + leg columns + combined)
    rows         — row data array
    total        — pinned-bottom TOTAL row object, or null to omit it
    csvColumns   — [{ header, key, format? }] for CSV export
    csvFilename  — download filename
-->
<script>
  import { untrack } from 'svelte';
  import { createGrid, ModuleRegistry, AllCommunityModule } from 'ag-grid-community';
  import { mkBaseGridOpts, syncGridRowHeightVar } from '$lib/data/algoGridUtils.js';
  ModuleRegistry.registerModules([AllCommunityModule]);
  import { portal } from '$lib/portal';
  import { pushLayer, popLayer } from '$lib/utils/layerStack.js';
  import { exportRowsToCsv } from '$lib/utils/csvExport.js';

  /** @type {{
   *   open?: boolean,
   *   onClose?: (() => void) | null,
   *   theme?: 'cream'|'dark',
   *   title?: string,
   *   caption?: string,
   *   columns?: any[],
   *   rows?: any[],
   *   total?: Record<string, any> | null,
   *   csvColumns?: { header: string, key: string, format?: (v: any) => string }[],
   *   csvFilename?: string,
   * }} */
  let {
    open        = false,
    onClose     = null,
    theme       = 'dark',
    title       = '',
    caption     = '',
    columns     = [],
    rows        = [],
    total       = null,
    csvColumns  = [],
    csvFilename = 'nav-breakdown.csv',
  } = $props();

  /** @type {HTMLElement|null} */
  let _el = $state(null);
  /** @type {import('ag-grid-community').GridApi|null} */
  let _grid = null;

  // Grid lifecycle — created fresh each time the popup OPENS (cheap: a
  // 3-5 column, handful-of-rows grid), destroyed on close/teardown so a
  // later open with a DIFFERENT kind's columns never reuses a stale
  // column-def set.
  //
  // `columns`/`rows`/`total` are read inside `untrack()` here —
  // deliberately NOT tracked dependencies of this effect (advisor-
  // reviewed fix, 2026-12-01). The underlying per-account store data
  // (`portfolioStore.positions.byAccount` etc.) can recompute at tick
  // rate during market hours (futures pricing reads `liveSnap()`), and
  // if this effect depended on `rows`, the grid would be torn down and
  // rebuilt on every tick while the popup is open — flicker, lost
  // scroll position, and the separate row-data-update effect below
  // would never get a chance to do its job. This effect depends ONLY on
  // `open`/`_el`; the initial paint reads whatever `rows`/`total`/
  // `columns` happen to hold at that instant (untracked), and the
  // update effect below (which DOES track `rows`/`total`) keeps the
  // grid's data current afterward via `setGridOption`, never a rebuild.
  $effect(() => {
    if (!open || !_el) return;
    const el = _el;
    untrack(() => {
      _grid = createGrid(el, {
        ...mkBaseGridOpts(),
        columnDefs: columns,
        rowData: rows,
        domLayout: 'autoHeight',
        pinnedBottomRowData: total ? [total] : [],
        getRowClass: (p) => (p.data?.account === 'TOTAL' || p.data?.account === 'Unattributed') ? 'totals-row' : '',
      });
      syncGridRowHeightVar(el);
    });
    return () => {
      try { _grid?.destroy(); } catch (_e) { /* already gone */ }
      _grid = null;
    };
  });

  // Row-data updates — the ONLY place `rows`/`total` are tracked
  // dependencies. Keeps the popup live if the operator leaves it open
  // while a poll (or a live tick, for the Unrealized popup's holdings
  // leg) lands a new figure, via `setGridOption` — never a grid
  // destroy/rebuild (same convention as NavBreakdown's own row-data
  // update effects).
  //
  // 2026-12-02 fix (close/reopen freeze, advisor-reviewed) — `rows`/
  // `total` MUST be read unconditionally, before the `_grid` null
  // check, not after it. Svelte 5's `$effect` dependency tracking is
  // derived fresh from whichever reactive values were ACTUALLY READ
  // during a given run — not from a fixed list declared up front. The
  // previous `if (!_grid) return;` guard sat BEFORE the `rows`/`total`
  // reads, so on any run where `_grid` was null (e.g. right after the
  // popup closes, when the effect above's cleanup nulls it), this
  // effect's run touched NEITHER `rows` NOR `total` — its dependency
  // set went empty, and an effect with zero tracked dependencies never
  // runs again, for the lifetime of this component instance. From that
  // point on, every later reopen's grid still got a correct INITIAL
  // snapshot (the create-grid effect above reads `rows`/`total`
  // untracked at creation time), but this effect — the ONLY thing that
  // keeps the grid updating while the popup stays open — was
  // permanently dead, so a later poll/tick landing while VIEWING a
  // reopened popup never reached the grid. Reading `rows`/`total` into
  // locals FIRST means every run of this effect re-subscribes to both,
  // regardless of `_grid`'s state that run, so the effect can never
  // starve itself of dependencies.
  $effect(() => {
    const r = rows, t = total;
    if (!_grid) return;
    _grid.setGridOption('rowData', r);
    _grid.setGridOption('pinnedBottomRowData', t ? [t] : []);
  });

  // Escape — shared layerStack coordinator (CLAUDE.md invariant: any
  // dismissible overlay registers via pushLayer/popLayer, never a raw
  // per-element/window keydown listener). Mirrors PositionStrip's own
  // NavBreakdown-popup Escape wiring verbatim.
  $effect(() => {
    if (!open) return;
    const id = pushLayer(() => onClose?.());
    return () => popLayer(id);
  });

  function _downloadCsv() {
    if (!csvColumns.length) return;
    const allRows = total ? [...rows, total] : rows;
    exportRowsToCsv(allRows, csvColumns, csvFilename);
  }
</script>

{#if open}
  <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
  <!-- svelte-ignore a11y_interactive_supports_focus -->
  <!-- svelte-ignore a11y_click_events_have_key_events -->
  <div class="ncb-overlay" role="presentation" use:portal
       onclick={(e) => { if (e.target === e.currentTarget) onClose?.(); }}>
    <div class="ncb-panel" class:ncb-cream={theme === 'cream'} role="dialog" aria-modal="true" aria-label={title}
         tabindex="-1" onclick={(e) => e.stopPropagation()}>
      <div class="ncb-header canonical-modal-header">
        <span class="ncb-title">{title}</span>
        <span class="ncb-actions canonical-card-btn-group">
          {#if csvColumns.length}
            <button type="button" class="ncb-icon-btn" onclick={_downloadCsv}
                    title="Download CSV" aria-label="Download CSV">
              <svg width="12" height="12" viewBox="0 0 16 16" fill="none"
                   stroke="currentColor" stroke-width="1.7" stroke-linecap="round"
                   stroke-linejoin="round" aria-hidden="true">
                <path d="M8 2v8M5 7l3 3 3-3M3 12.5h10" />
              </svg>
            </button>
          {/if}
          <button type="button" class="ncb-close" onclick={() => onClose?.()} aria-label="Close">×</button>
        </span>
      </div>
      <div class="ncb-body">
        <div class="ag-theme-quartz {theme === 'cream' ? 'ag-theme-ramboq' : 'ag-theme-algo'} ncb-ag" bind:this={_el}></div>
        {#if caption}
          <div class="ncb-caption"><span>{caption}</span></div>
        {/if}
      </div>
    </div>
  </div>
{/if}

<style>
  /* Dim backdrop, centered panel — the correct positioning for a card
     sitting in normal page flow (vs. PositionStrip's click-anchored
     flyout, which only makes sense for a pill inside a fixed strip).
     Same dim-backdrop convention ChartModal/ConfirmModal already use on
     this exact public page. */
  .ncb-overlay {
    position: fixed;
    inset: 0;
    z-index: var(--z-drawer);
    background: rgba(8, 12, 20, 0.55);
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 1rem;
    box-sizing: border-box;
  }

  /* Panel chrome mirrors PositionStrip's `.ps-breakdown-panel` — the
     "NavStrip popup window format" this feature is explicitly asked to
     match (amber-halo dark panel, header outside the scroll container
     so the close button never drifts off a scrollbar gutter). */
  .ncb-panel {
    width: min(26rem, calc(100vw - 2rem));
    max-height: min(70vh, 32rem);
    overflow: hidden;
    display: flex;
    flex-direction: column;
    background: var(--card-bg-gradient);
    border: 1px solid rgba(251, 191, 36, 0.55);
    border-radius: 6px;
    box-shadow: 0 8px 32px rgba(0, 0, 0, 0.5);
    outline: var(--modal-frame-ring);
    outline-offset: -2px;
  }

  .ncb-header {
    justify-content: space-between;
    flex-shrink: 0;
  }
  .ncb-title {
    font-family: var(--font-numeric);
    font-size: var(--fs-md);
    font-weight: 700;
    letter-spacing: 0.08em;
    color: var(--algo-cyan-text);
    text-transform: uppercase;
  }
  .ncb-actions {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
  }
  .ncb-icon-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 1.4rem;
    height: 1.4rem;
    background: var(--algo-cyan-bg, rgba(34,211,238,0.08));
    border: 1px solid var(--algo-cyan-border, rgba(34,211,238,0.30));
    border-radius: 3px;
    color: var(--c-info, #22d3ee);
    cursor: pointer;
    flex-shrink: 0;
    padding: 0;
    transition: background 0.08s, border-color 0.08s;
  }
  .ncb-icon-btn:hover {
    background: rgba(34,211,238,0.14);
    border-color: rgba(34,211,238,0.65);
  }
  .ncb-close {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 1.4rem;
    height: 1.4rem;
    border: 1px solid var(--algo-red-border-soft);
    border-radius: 3px;
    color: var(--c-short);
    font-size: var(--fs-xl);
    line-height: 1;
    cursor: pointer;
    outline: none;
    background: var(--close-btn-danger-bg);
    transition: background 0.1s;
    flex-shrink: 0;
  }
  .ncb-close:hover { background: var(--close-btn-danger-bg-hover); }

  .ncb-body {
    overflow-y: auto;
    flex: 1 1 auto;
    min-height: 0;
    display: flex;
    flex-direction: column;
  }
  .ncb-ag { width: 100%; }
  /* AG's own inner-DOM border ring would double up with .ncb-panel's own
     border — same zeroing MarketPulse/NavBreakdown already apply. */
  :global(.ncb-ag .ag-root-wrapper) {
    border: none !important;
    border-radius: 0 !important;
  }

  .ncb-caption {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: var(--fs-sm);
    color: var(--algo-muted);
    letter-spacing: 0.04em;
    padding: 0.35rem 0.5rem;
    background: var(--card-bg-gradient);
    border-top: 1px solid rgba(126,151,184,0.10);
    flex-shrink: 0;
  }
  .ncb-caption span { flex: 1; }

  /* ── Cream variant (theme='cream', public /performance) ──────────────
     Operator (2026-12-01): "the performance page popup windows should
     use public page color palette" — the default rules above (navy
     gradient panel, amber halo, cyan title) are the NavStrip/.algo-card
     dark palette, correct for the /dashboard embed but visually jarring
     against the cream public page. These overrides reuse the EXACT
     tokens app.css's own `.card-theme-cream` block defines (same values
     NavCard.svelte itself already renders with) — not a new palette.
     They are literal values, not var() lookups: this component is
     `use:portal`-ed to document.body, which is not a descendant of the
     `.card-theme-cream` wrapper div, so those custom properties are not
     in scope here (see the `theme` prop's own doc-comment above for why
     the choice has to be resolved by the caller instead). */
  .ncb-panel.ncb-cream {
    background: #fffdf8;              /* --card-surface-bg */
    border: 1px solid #ddd8ce;         /* --card-surface-border */
    box-shadow: 0 8px 32px rgba(12, 24, 48, 0.18);
    outline: none;
  }
  /* .ncb-header also carries the shared `canonical-modal-header` class
     (app.css), which paints a cyan gradient + cyan border-bottom meant
     for the dark/algo modal family — override both for the cream
     variant, scoped to this component only. */
  .ncb-cream .ncb-header {
    background: linear-gradient(180deg, rgba(143, 96, 0, 0.12) 0%, rgba(143, 96, 0, 0.04) 100%);
    border-bottom: 1px solid rgba(143, 96, 0, 0.18);
  }
  .ncb-cream .ncb-title {
    color: #7a5e1e;                    /* --card-label-text */
  }
  .ncb-cream .ncb-icon-btn {
    background: rgba(143, 96, 0, 0.08);
    border: 1px solid rgba(143, 96, 0, 0.30);
    color: #8f6000;                    /* --card-accent-text */
  }
  .ncb-cream .ncb-icon-btn:hover {
    background: rgba(143, 96, 0, 0.14);
    border-color: rgba(143, 96, 0, 0.55);
  }
  .ncb-cream .ncb-caption {
    color: #736448;                    /* --card-muted-text */
    background: #fffdf8;               /* --card-surface-bg */
    border-top: 1px solid #e0d9cc;      /* --card-divider */
  }
</style>
