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

  Hides itself when `onClick` is null AND `disabled` is false, so
  CardControls can always render it unconditionally and it simply
  disappears on non-grid cards.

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

  `disabled` (additive, default false — every existing caller unaffected,
  2026-12-01, operator: "this should be enabled to authenticated users.
  for others it should be shown, but disabled"): an auth/capability-gated
  caller passes `onClick={null}` (as it already did) PLUS `disabled`
  so the button renders VISIBLE-but-inert instead of vanishing — the
  "hide entirely when unavailable" convention above is for cards with no
  download at all, never for a download a visitor merely isn't allowed
  to use yet. The default tooltip becomes "Sign in to download" in this
  state, unless the caller passes an explicit `title`.
-->
<script>
  let {
    /** Callback invoked on click. Pass null to hide the button entirely
     *  (unless `disabled` is also true — see that prop's own doc). */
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
    /** True to render the button VISIBLE but inert (native `disabled`,
     *  dimmed) instead of hiding it — e.g. an unauthenticated/demo
     *  visitor viewing a card whose download requires sign-in. Default
     *  false (every existing caller unaffected). Keeps the button
     *  rendered even when `onClick` is null, which otherwise hides it. */
    disabled = false,
  } = $props();

  // "Sign in to download" only applies to the auth-gated disabled state,
  // never to the genuine in-flight `loading` state (which keeps its own
  // "Download {label} as CSV" / caller-supplied busy text unchanged).
  const _defaultTitle = $derived(
    disabled && !loading ? 'Sign in to download' : `Download ${label} as CSV`,
  );
</script>

{#if onClick != null || disabled}
  <button
    type="button"
    class="grid-download-btn algo-icon-btn"
    class:with-auto-margin={autoMargin}
    class:is-loading={loading}
    disabled={loading || disabled}
    aria-busy={loading}
    title={title ?? _defaultTitle}
    aria-label={title ?? _defaultTitle}
    onclick={(loading || disabled) ? undefined : onClick}>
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
  /* Auth/capability-gated inert state — reuses the app-wide
     `--btn-disabled-opacity` token (app.css), same convention
     `.btn-primary:disabled` / `.btn-secondary:disabled` already use.
     Defined BEFORE `.is-loading` below so the loading state's own
     opacity/cursor wins when both are true at once (same specificity,
     source order decides) — a caller should never see the loading
     treatment regress when it also happens to be auth-disabled. */
  .grid-download-btn:disabled {
    opacity: var(--btn-disabled-opacity, 0.45);
    cursor: not-allowed;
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
