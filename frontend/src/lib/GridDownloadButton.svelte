<!--
  GridDownloadButton — one-click CSV download trigger for a card's grid.

  Renders a small cyan-400 down-arrow icon (same palette as GridSearchButton /
  CollapseButton / FullscreenButton). Click immediately invokes `onClick`; no
  expanded state. The host component (CardControls) owns the actual gridApi call
  — this component is purely a styled affordance.

  Usage:
    <GridDownloadButton
      onClick={() => myGrid?.exportDataAsCsv({ fileName: 'positions.csv' })}
      label="Positions"
    />

  Hides itself when `onClick` is null so CardControls can always render it
  unconditionally and it simply disappears on non-grid cards.

  `loading` / `title` (both additive, default false / null — every
  existing caller is unaffected): opt a caller into a genuine busy state
  for a slow, non-CSV download (e.g. a server-rendered video clip) instead
  of the instant-CSV-export default. While `loading` is true the icon
  spins (reuses the app-wide `rbq-spin` keyframe, same one CardHeader's
  own spinner slot uses) and the click handler is blocked — mirrors
  RefreshButton's own loading convention so a slow action anywhere in a
  card header behaves the same way. `title` overrides the default
  "Download {label} as CSV" tooltip/aria-label text for a caller whose
  download isn't a CSV.
-->
<script>
  let {
    /** Callback invoked on click. Pass null to hide the button entirely. */
    onClick = null,
    /** Card name for a11y / tooltip. */
    label = 'grid',
    /**
     * When true (default), applies `margin-left: auto` so the button
     * self-positions to the far right in a flex row. Set false when the
     * parent flex container (CardControls spacer, caption flex, etc.)
     * already handles right-alignment — prevents competing auto-margins
     * from fighting for free space in fullscreen or resized layouts.
     */
    autoMargin = true,
    /** True while a slow download is in flight — spins the icon, blocks
     *  the click, sets aria-busy. Default false (instant CSV export). */
    loading = false,
    /** Override the default "Download {label} as CSV" tooltip/aria-label.
     *  Pass a two-state string pair's resolved text (e.g. "Rendering
     *  payoff clip…" while loading) from the caller. */
    title = null,
  } = $props();
</script>

{#if onClick != null}
  <button
    type="button"
    class="grid-download-btn algo-icon-btn"
    class:with-auto-margin={autoMargin}
    class:is-loading={loading}
    disabled={loading}
    aria-busy={loading}
    title={title ?? `Download ${label} as CSV`}
    aria-label={title ?? `Download ${label} as CSV`}
    onclick={loading ? undefined : onClick}>
    {#if loading}
      <!-- Spin reuses the shared app-wide rbq-spin keyframe (app.css) —
           same one CardHeader's own ch-spin slot animates with. -->
      <svg class="gdb-spin" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true">
        <circle cx="8" cy="8" r="5.5"
          fill="none" stroke="currentColor" stroke-width="2"
          stroke-linecap="round"
          stroke-dasharray="9 30" />
      </svg>
    {:else}
      <!--
        Down-arrow-into-tray icon — same stroke weight (1.7) as the magnifying
        glass in GridSearchButton and the chevron in CollapseButton so the
        cluster reads as one consistent family.
      -->
      <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true">
        <!-- vertical stem -->
        <line x1="8" y1="2" x2="8" y2="10"
          stroke="currentColor" stroke-width="1.7" stroke-linecap="round" />
        <!-- arrowhead -->
        <polyline points="5,7.5 8,11 11,7.5"
          fill="none" stroke="currentColor" stroke-width="1.7"
          stroke-linecap="round" stroke-linejoin="round" />
        <!-- tray base -->
        <line x1="3" y1="13.5" x2="13" y2="13.5"
          stroke="currentColor" stroke-width="1.7" stroke-linecap="round" />
      </svg>
    {/if}
  </button>
{/if}

<style>
  /* Box-model/palette (display/align/justify/size/padding/margin/
     background/border/radius) now live in the shared `.algo-icon-btn`
     class (app.css, 2026-10-13 reusability sweep Part A) — this
     component's base rule was byte-identical to the shared default. */
  .grid-download-btn {
    color: var(--c-info);
    cursor: pointer;
    transition: background 0.12s, color 0.12s, border-color 0.12s;
    flex-shrink: 0;
  }
  /* Apply auto-margin only when the parent hasn't opted out via
     autoMargin={false}. Standalone use (PerformancePage, NavBreakdown
     caption) retains self-positioning. CardControls passes false so
     the spacer before it handles right-alignment without conflict. */
  .grid-download-btn.with-auto-margin {
    margin-left: auto;
  }
  .grid-download-btn:hover {
    background: rgba(34, 211, 238, 0.26);
    border-color: rgba(34, 211, 238, 0.85);
    color: #67e8f9;
  }
  .grid-download-btn:focus-visible {
    outline: 2px solid rgba(34, 211, 238, 0.65);
    outline-offset: 1px;
  }
  .grid-download-btn.is-loading {
    cursor: default;
    opacity: 0.75;
  }
  .gdb-spin {
    animation: rbq-spin 0.9s linear infinite;
  }

  /*
    When the search input or search button directly precedes this button,
    cancel the auto-margin so the cluster stays tight. Only applies when
    `autoMargin` is true (i.e. the .with-auto-margin class is present);
    CardControls sets autoMargin={false} so these selectors are moot for
    the cluster case anyway.
  */
  :global(.grid-search-btn) + .grid-download-btn.with-auto-margin,
  :global(.grid-search-input) + .grid-download-btn.with-auto-margin {
    margin-left: 0;
  }
</style>
