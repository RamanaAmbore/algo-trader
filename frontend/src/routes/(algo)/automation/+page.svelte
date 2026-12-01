<script>
  import { onMount, onDestroy, getContext, untrack } from 'svelte';
  import { logTime, lifespanChip, visibleInterval } from '$lib/stores';
  import AlgoTimestamp from '$lib/AlgoTimestamp.svelte';
  import PageHeaderActions from '$lib/PageHeaderActions.svelte';
  import RefreshButton from '$lib/RefreshButton.svelte';
  import StaleBanner from '$lib/StaleBanner.svelte';
  import { toast } from '$lib/data/toastStore.svelte.js';
  import {
    fetchAgents, activateAgent, deactivateAgent, deleteAgent, updateAgent,
    fetchSimStatus,
    startSimForAgent,
    fetchAgentRenderers, fetchSetting,
  } from '$lib/api';
  import ActivityLogSurface from '$lib/ActivityLogSurface.svelte';
  import AutomationTabs from '$lib/AutomationTabs.svelte';
  import CardHeader from '$lib/CardHeader.svelte';
  import Select from '$lib/Select.svelte';
  import DisclosureChevron from '$lib/DisclosureChevron.svelte';
  import ConfirmModal from '$lib/ConfirmModal.svelte';
  import ConsoleTab from '$lib/automation/ConsoleTab.svelte';
  import {
    KIND_CARDS, classifyAgentCardId, groupRowsByGroup, kindCounts,
    filterAgentRowsByCard, STATUS_FILTERS, filterRowsByStatus,
  } from '$lib/data/automationKinds.js';
  import {
    fetchAgentCatalog, decompileAgent,
    decompileToken, lookupAgentCliEntry,
  } from '$lib/command/grammars/agents.js';
  import { pushLayer, popLayer } from '$lib/utils/layerStack.js';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';

  let agents      = $state([]);
  let loading     = $state(true);
  let error       = $state('');
  let logTab      = $state('agent');
  const algoStatus = getContext('algoStatus');
  const isDemo = $derived(algoStatus.isDemo);

  // ── Tab state (Sprint B 2026-10 added Console; Sprint C 2026-10 folded
  //    Brackets + Tokens tabs into the Agents-tab kind-card structure, so
  //    only 'console'/'agents' remain). Seeded from ?tab= on mount;
  //    written back via replaceState so a reload / bookmark preserves
  //    the tab without adding a history entry per click. A stale
  //    bookmarked `?tab=brackets`/`?tab=tokens` (Sprint 9 era, before
  //    this redesign) lands on 'agents' with that kind-card preselected
  //    instead of a dead tab — see the `$effect` below. */
  let activeTab = $state(/** @type {'console'|'agents'} */ ('agents'));
  function setActiveTab(/** @type {string} */ id) {
    activeTab = /** @type {any} */ (id);
    const url = new URL(window.location.href);
    url.searchParams.set('tab', id);
    goto(url.pathname + '?' + url.searchParams.toString(), { replaceState: true, noScroll: true, keepFocus: true });
  }

  // Console tab's CLI text + edit-mode target — kept at page level (not
  // inside ConsoleTab's own internal state) so the Agents-tab row list's
  // Edit action (below) can write into it, and so both survive a tab
  // switch away from Console and back. Bound two-way into ConsoleTab.
  let _consoleCliText = $state('');
  /** @type {{rowKind: 'cycle'|'event'|'template', ref: string|number, label: string, hadExplicitAlert?: boolean} | null} */
  let _consoleEditTarget = $state(null);

  /** Command-history audit trail for LogPanel's Console tab (2026-10-18
   *  rename + wiring — see CLAUDE.md "Rename Terminal tab to Console").
   *  Populated from ConsoleTab's own `onResult` callback, which fires on
   *  every real CLI compile/save/submit outcome (order, cancel-all,
   *  agent/bracket/token create+update) — the SAME outcomes that already
   *  drive ConsoleTab's internal toast.success/toast.error calls. Capped
   *  to the last 200 entries so a long session doesn't grow unbounded. */
  let _cmdHistory = $state(/** @type {{status: '✓'|'✗', message: string, time: string}[]} */ ([]));
  function _onConsoleResult(/** @type {{status: '✓'|'✗', message: string}} */ entry) {
    _cmdHistory = [..._cmdHistory, { ...entry, time: new Date().toISOString() }].slice(-200);
  }

  // Statement-kind hint selector (relocated from ConsoleTab.svelte, 2026-10
  // "remove Workspace header" pass) — now a dropdown sharing the Console/
  // Agents tab row instead of a separate pills row inside ConsoleTab.
  //
  // Revised 2026-10-18 (operator, second pass): the first revision wrote
  // each kind's sample straight into `_consoleCliText` (real bound text)
  // and tracked an `_isSeedActive` flag to tell "untouched sample" apart
  // from "operator typed something", clearing it back to '' on focus.
  // Operator found this still broken in real use — "switching ... does
  // not change cli text sample text... it stays static. if it changes,
  // it shows as real text entered, instead of erasing it waiting for
  // user inputs" — i.e. exactly the two failure modes a hand-rolled
  // "is this still the untouched seed" flag is prone to (a stale flag
  // means a kind switch no-ops; a live flag means the seed reads back
  // as committed content instead of placeholder-style input guidance).
  // Fix: stop writing samples into the real value at all. `_kindHint`
  // now drives AgentCliEditor's own native `placeholder` prop (already
  // existed, unused by this host) instead of `_consoleCliText` — a
  // browser placeholder can never be mistaken for real content (it's
  // not part of the textarea's value, so it can't be submitted/compiled,
  // and typing anything makes it vanish for free, no JS needed), and
  // switching kinds is just a prop reassignment with zero stale-flag
  // bookkeeping. The real dispatch decision still always comes from
  // ConsoleTab's own `classifyConsoleStatement(value)` on the typed
  // text, never from this selector — it's a pure UI hint.
  // 2026-10-31 — operator: "we can call them action agent, alert agent,
  // bracket and order in that sequence in dropdown". Order and labels
  // only; `_KIND_SEED`'s keys are unaffected — this is purely the
  // dropdown's own display sequence and text.
  //
  // 2026-11-01 — operator: "console can have dropdown with same labels
  // as agents with the exception of order. the default in both cases
  // is same with the exception of count, the sequence should also be
  // same." `_kindHint`'s default below used to be `'order'` — a
  // leftover from BEFORE this reorder, when `_KIND_OPTIONS` had `order`
  // FIRST. The reorder above moved `agent` to first position but never
  // updated the default to follow it, so Console silently kept
  // defaulting to the OLD first item. Agents-tab's own default
  // (`_activeCard`, below) already defaults to `'agents'` (Action agent)
  // — changed here to match, so both dropdowns now default to the SAME
  // kind. The only difference between the two is the Agents-tab label's
  // trailing count suffix ("Action agent (12)" vs plain "Action agent"
  // here) — display-only, not a default-kind mismatch.
  //
  // 2026-11 (Track 3, T3.4, Bracket/Template/GTT removal, operator: "in
  // automation, the brackets dropdown should not exist, as bracket are
  // no longer available") — the `bracket` entry/seed is removed from
  // this dropdown; `bracket(...)` is now a hard compile error in
  // agents.js, so suggesting it here would be misleading.
  const _KIND_OPTIONS = ['agent', 'alert', 'order'];
  const _KIND_LABELS = { agent: 'Action agent', alert: 'Alert agent', order: 'Order' };
  const _KIND_SEED = {
    order: 'order(account="", symbol="", side="BUY", lots=1)',
    agent: 'WHEN pnl_pct@positions.total <= -5 DO alert(telegram)',
    alert: 'alert(telegram)',
  };
  let _kindHint = $state('agent');
  const _consolePlaceholder = $derived(_KIND_SEED[_kindHint] || '');

  function _pickKind(/** @type {string} */ k) {
    _kindHint = k;
  }

  /** Leading-TOKEN detector for the kind-selector sync below — deliberately
   *  reads the raw text's own first word, NOT the compiled statement's own
   *  `kind`. Those two disagree for the "Alert" bucket: a bare
   *  `alert(telegram)` statement (no WHEN/DO at all — a preamble-only
   *  statement, Sprint [grammar-unify]) compiles to `kind:'agent'`
   *  (compileStatement's own dispatch — see agents.js), the SAME compiled
   *  kind an ordinary `WHEN...DO...` statement gets, even though
   *  textually it's the "Alert" bucket the operator picked. The
   *  selector's job is to reflect what the operator TYPED, not which
   *  JSON shape it happens to compile to. (The `bracket` branch was
   *  removed 2026-11, Track 3 T3.4, Bracket/Template/GTT removal —
   *  `bracket(...)` is now a hard compile error, never a kind hint.) */
  function _detectKindHint(/** @type {string} */ text) {
    const t = String(text || '').trimStart();
    if (/^(order|place_order)\s*\(/i.test(t)) return 'order';
    if (/^(when|do)\b/i.test(t)) return 'agent';
    if (/^alert\b/i.test(t)) return 'alert';
    return null;
  }

  // Keeps the selector in sync with whatever the typed text's leading
  // token actually is. Intentionally does nothing when the text doesn't
  // start with one of these five keywords (mid-typing, a bare
  // `token(...)`, or legacy/empty text) — the selector simply keeps
  // showing whatever the operator last picked.
  $effect(() => {
    const k = _detectKindHint(_consoleCliText);
    if (k) _kindHint = k;
  });

  // Sprint B (2026-10) — single reactive effect (not a one-shot onMount
  // read) on `page.url`: `?tab=` must keep working on a WITHIN-page
  // navigation to this same route, not just on first mount — SvelteKit
  // reuses this component instance for a same-route navigation.
  // Sprint C — `?tab=brackets`/`?tab=tokens` (pre-redesign bookmarks)
  // redirect to the Agents tab with the matching kind-card preselected,
  // rather than landing on a tab that no longer exists. `?tab=tokens`
  // now lands on the 'agents' card itself (2026-10-12 — Templates folded
  // into Agents, no separate card left to preselect). `?tab=brackets`
  // ALSO now lands on the 'agents' card (2026-11, Track 3 T3.4,
  // Bracket/Template/GTT removal — the Brackets kind-card itself is
  // gone, so there is no matching card left to preselect either; a
  // stale bookmark must never land on a blank/nonexistent card).
  // Bug fix (2026-10, operator: "need to click two times on agents tab to
  // switch — that is a bug") — this effect's job is ONE-DIRECTIONAL sync
  // (URL -> activeTab), for direct navigation/bookmarks/back-forward. But
  // reading `activeTab`/`_activeCard` for the comparison checks ALSO
  // subscribed this effect to THEM, not just to `page.url` — so the
  // instant `setActiveTab('agents')` wrote `activeTab = 'agents'`
  // synchronously, this effect re-ran before `goto()`'s async navigation
  // had updated `page.url`, saw the STILL-STALE `t === 'console'`, and
  // "corrected" activeTab right back to 'console' — one click looked like
  // a no-op, and a second click (by then `page.url` had caught up) was
  // needed to make it stick. `untrack()` keeps the comparison/write reads
  // out of this effect's dependency list, so it only ever re-runs in
  // response to a genuine `page.url` change, never activeTab's own.
  $effect(() => {
    const t = page.url.searchParams.get('tab');
    untrack(() => {
      if (t === 'console' && activeTab !== 'console') activeTab = 'console';
      else if ((t === 'brackets' || t === 'tokens') && _activeCard !== 'agents') { activeTab = 'agents'; _activeCard = 'agents'; }
    });
  });

  // Global simulator status — when active, the Agent-events panel swaps to
  // the simulator's event stream so operators only see sim results in the
  // algo pages while the sim is running.
  let simActive   = $state(false);

  // The Brackets card's own template catalog warm-up (`loadOrderTemplates()`
  // / `orderTemplatesStore` / `_allTemplates`) was removed 2026-11 (Track
  // 3, T3.4, Bracket/Template/GTT removal) along with the card itself.

  // ── Kind-card toggle-filter / row-list (2026-10-12, revised per operator
  //    instruction: "use order status cards as reference... keep agent
  //    status cards always, and show the agent rows below when a status
  //    card pressed... toggle... instead of using go back functionality").
  //    Matches OrderBook.svelte's `.ob-status-bar`/`.ob-sc` exactly: the
  //    kind cards are ALWAYS rendered (never replaced by a drilled-down
  //    screen), exactly one is active at a time (radio-style, no deselect,
  //    mirroring `_activeStatus`/`_internalStatus` there), and clicking a
  //    DIFFERENT card just changes which kind's rows render in the SAME
  //    row-list below — no navigation, no Back button.
  //
  //    The separate per-kind `#group=` TAB layer (Sprint C) is REMOVED —
  //    operator instruction: "show the group tag in the row, sort the
  //    rows on group tag" instead of a tab-per-group UI. `_expandedRowKey`
  //    is a `${cardId}:${slugOrId}` key for the one row currently expanded
  //    for "view" (read-only), at most one open at a time, same UX as the
  //    old flat grid's `expandedSlug`. */
  let _activeCard = $state('agents');
  let _expandedRowKey = $state(/** @type {string|null} */ (null));

  function selectCard(/** @type {string} */ cardId) {
    _activeCard = cardId;
    _expandedRowKey = null;
    if (cardId === 'alerts' && !renderers.length) loadRenderers();
  }

  // 2026-11-30 (operator: "one more dropdown for active and inactive...
  // Active as default... it should have active, inactive, all as
  // options. the options should apply to action agents or alert agents
  // based on what is selected") — a SECOND, independent dropdown next to
  // the kind-card one. `_activeCardRows` below already applies both
  // filters in sequence (kind first, then status), so switching either
  // dropdown re-filters the same combined row list — never a separate
  // code path per kind.
  let _statusFilter = $state('active');

  function selectStatusFilter(/** @type {string} */ statusId) {
    _statusFilter = statusId;
    _expandedRowKey = null;
  }

  // 2026-11-30 — counts reflect the current status filter too, so
  // "Action agent (N)" never shows a bigger N than the rows actually
  // visible under the default Active filter.
  const _cardCounts = $derived(kindCounts(filterRowsByStatus(agents, _statusFilter)));

  /** Every row belonging to the currently-selected card AND matching
   *  the currently-selected status filter, in its own kind's own shape
   *  (`AgentInfo` for agents/alerts/templates). */
  const _activeCardRows = $derived.by(() =>
    filterRowsByStatus(filterAgentRowsByCard(agents, _activeCard), _statusFilter)
  );

  /** Rows sorted by `group` (reuses `groupRowsByGroup`'s existing
   *  alphabetical-named-groups-first, ungrouped-bucket-last convention —
   *  flattened into one list instead of one list per tab, now that the
   *  tab UI itself is gone). Groups are still strictly per-kind
   *  (CLAUDE.md, Sprint C) since `_activeCardRows` is already filtered to
   *  ONE card's own rows above. */
  const _sortedActiveCardRows = $derived(
    groupRowsByGroup(_activeCardRows).flatMap((g) => g.rows)
  );

  function toggleRowView(/** @type {string} */ key) {
    _expandedRowKey = _expandedRowKey === key ? null : key;
    // A row collapsing removes its JSON-preview click-to-describe panel
    // from the DOM — clear the state (and its Escape-layer entry, via the
    // `$effect` below) so it can't dangle across an unrelated row's later
    // expand.
    _paramDescResult = null;
  }

  // One shared CLI-catalog fetch for Edit's decompile step — separate
  // from ConsoleTab's OWN internal fetch (ConsoleTab is usable/testable
  // standalone); a small duplicate network call, deliberately accepted
  // rather than threading the catalog through as a prop this sprint.
  let _editCatalog = $state(/** @type {any} */ (null));
  async function _ensureEditCatalog() {
    if (_editCatalog) return _editCatalog;
    _editCatalog = await fetchAgentCatalog();
    return _editCatalog;
  }

  // Click-to-describe on the Automation page's read-only JSON-preview card
  // (.claude/PLAN.md, Part 2) — a DIFFERENT surface from AgentCliEditor's
  // own CLI-grammar-text click-to-describe (`describeTokenAt`): this is
  // plain `JSON.stringify(a.params, null, 2)` text, not parseable grammar
  // text, so `describeTokenAt` does not apply here. Resolves a top-level
  // JSON key's description via the SAME catalog data
  // (`lookupAgentCliEntry(...).paramsSchema`), just keyed by the JSON
  // field name directly instead of by lexer token — no new description
  // table. Reuses the SAME dedicated-`$state` + dismiss pattern
  // AgentCliEditor's own click-to-describe uses (dedicated `$state`
  // written imperatively inside a click handler, dedicated Escape-layer
  // entry, click-outside dismiss) rather than inventing a third pattern.
  /** @type {{name:string, description:string}|null} */
  let _paramDescResult = $state(null);

  async function _onParamKeyClick(/** @type {string} */ actionType, /** @type {string} */ key) {
    let catalog;
    try { catalog = await _ensureEditCatalog(); } catch { _paramDescResult = null; return; }
    const entry = lookupAgentCliEntry(actionType, catalog, 'do');
    const spec = entry?.paramsSchema?.[key];
    _paramDescResult = spec ? { name: key, description: spec.description || '' } : null;
  }

  // 2026-11-03, operator: "why render does not help when I click on it
  // during edit" — the action's own TYPE label (`a.type`, e.g. "render")
  // had no click handler at all, only its param KEYS did (above). For a
  // `render`-kind action there ARE no param keys to click in the first
  // place: the backend's real shape is the flat `{"type": "render",
  // "render": "error", "gate": true}` (`render`/`gate` are siblings of
  // `type`, never nested under a `params` object — see
  // event_agents.py's own SEEDED_AGENTS literals), so `a.params` is
  // undefined and the whole clickable-params block never renders. This
  // gives the type label itself the identical describe-panel treatment,
  // reusing `_paramDescResult` (one panel, same dismiss/Escape wiring).
  // `lookupAgentCliEntry(actionType, catalog, 'do')` — explicit 'do'
  // clauseKind, not the 2-arg default `null` `_onParamKeyClick` used to
  // pass — is what actually resolves `catalog.renderAction` (a lone
  // object outside the `actions` Map; see
  // `_lookupAnyCatalogEntry`'s own 2026-11-03 comment in agents.js).
  async function _onActionTypeClick(/** @type {string} */ actionType) {
    let catalog;
    try { catalog = await _ensureEditCatalog(); } catch { _paramDescResult = null; return; }
    const entry = lookupAgentCliEntry(actionType, catalog, 'do');
    _paramDescResult = entry ? { name: actionType, description: entry.description || '' } : null;
  }

  // Escape-stack entry (same `layerStack.js` coordinator AgentCliEditor's
  // own click-to-describe panel uses) so Escape dismisses this panel
  // without bubbling to any host modal.
  /** @type {string | null} */
  let _paramDescEscapeLayerId = null;
  $effect(() => {
    if (_paramDescResult) {
      _paramDescEscapeLayerId = pushLayer(() => { _paramDescResult = null; });
    } else if (_paramDescEscapeLayerId) {
      popLayer(_paramDescEscapeLayerId);
      _paramDescEscapeLayerId = null;
    }
  });

  // Click-outside dismiss — mirrors AgentCliEditor's own preview-panel
  // click-outside convention (InfoHint's pattern). `.preview-action`
  // wraps every action's own type label + params block, including the
  // clickable key spans — a click landing anywhere else on the page
  // dismisses the panel.
  $effect(() => {
    if (!_paramDescResult) return;
    function onDocClick(/** @type {MouseEvent} */ e) {
      const t = /** @type {Node} */ (e.target);
      if (t && t instanceof Element && t.closest('.preview-action')) return;
      _paramDescResult = null;
    }
    document.addEventListener('mousedown', onDocClick);
    return () => document.removeEventListener('mousedown', onDocClick);
  });

  /** Splits one action's pretty-printed `JSON.stringify(params, null, 2)`
   *  text into displayable lines, flagging ONLY a top-level key line
   *  (exactly 2-space indent, `"key": ...`) as clickable — a nested
   *  object/array's own inner keys (4+ space indent) stay plain text, per
   *  the plan's explicit "top-level JSON keys" scope. Regex-based rather
   *  than a real JSON-position parse since the display text IS already
   *  the canonical `JSON.stringify` output with a fixed, known shape
   *  (2-space indent step) — simpler than parsing the object and
   *  re-serializing with position tracking for a read-only preview. */
  function _paramJsonLines(/** @type {any} */ params) {
    const text = JSON.stringify(params, null, 2);
    return text.split('\n').map((line) => {
      const m = /^(\s{2})"([A-Za-z0-9_]+)":(.*)$/.exec(line);
      if (!m) return { text: line, clickable: false, key: null };
      return { indent: m[1], key: m[2], rest: m[3], clickable: true };
    });
  }

  /** Edit action for any row, any kind — decompiles the row's current
   *  JSON into CLI text and switches to the Console tab with edit-mode
   *  armed (Save routes through UPDATE, never CREATE — see
   *  ConsoleTab's own `_EDIT_KIND_FOR_ROW_KIND`). On a decompile
   *  failure shows the error and stays on the row — NEVER switches to
   *  Console with an empty/broken box.
   *
   *  Dispatch is keyed on `row.kind`, NOT `cardId` — since 2026-10-12,
   *  `kind='template'` rows share the 'agents' card with ordinary cycle
   *  agents (Templates folded into Agents), so `cardId === 'agents'` no
   *  longer implies `row.kind` is 'cycle'. (The `cardId === 'brackets'`
   *  branch was removed 2026-11, Track 3 T3.4, Bracket/Template/GTT
   *  removal — the Brackets kind-card no longer exists.) */
  async function editRow(/** @type {string} */ cardId, /** @type {any} */ row) {
    let catalog;
    try { catalog = await _ensureEditCatalog(); }
    catch { toast.error('CLI catalog unavailable'); return; }

    let dec, ref;
    /** @type {'cycle'|'event'|'template'|undefined} */
    let rowKind;
    try {
      if (row.kind === 'template') {
        rowKind = 'template';
        ref = row.slug;
        dec = decompileToken(row, catalog);
      } else if (cardId === 'agents' || cardId === 'alerts') {
        rowKind = row.kind === 'event' ? 'event' : 'cycle';
        ref = row.slug;
        // Wave 2 (grammar-unification) — `decompileAgent` now handles a
        // `log` condition leaf and a `render` action generically (an
        // event-kind row is an ordinary `agent_stmt` syntax-wise); the
        // dedicated `decompileEventAgent` is retired.
        dec = decompileAgent(row, catalog);
      } else {
        return;
      }
    } catch (e) {
      // Decompilers are written to return {text:null, errors} rather than
      // throw — this catch is a defensive backstop only, so a genuine bug
      // surfaces as a toast instead of a silent no-op click.
      toast.error(`Decompile failed: ${(e?.message || 'unknown error').slice(0, 100)}`);
      return;
    }

    if (!dec.text) {
      toast.error((dec.errors?.[0]?.message || 'cannot be edited via CLI yet').slice(0, 120));
      return;
    }
    _consoleCliText = dec.text;
    // Design item 0.C — the loaded row's OWN `has_explicit_alert` value,
    // threaded through so `updateConsoleAgent` can apply the
    // sticky-false-unless-already-true rule on Save (never derive this
    // from the freshly recompiled text alone — see that function's own
    // doc for why).
    _consoleEditTarget = { rowKind, ref, label: row.name || row.slug, hadExplicitAlert: row.has_explicit_alert === true };
    setActiveTab('console');
  }

  // 2026-11-06 (operator: "there should be reset button cli header so
  // that when pressed, the entry should be cleared. if editing an
  // existing agent, the edit should stop, the cli window should be
  // empty... you can remove edit cancel button") — `_consoleCliText`/
  // `_consoleEditTarget` are already two-way bound into ConsoleTab
  // (`bind:value`/`bind:editTarget` below), so clearing them here has
  // the identical effect to ConsoleTab's own internal `cancelEdit()`
  // (value='', editTarget=null) with no new prop/export needed on the
  // child. Replaces the former bottom-of-editor "Cancel edit" button,
  // which only existed while actively editing — this one is always
  // visible in the header and also doubles as "clear the entry" for a
  // fresh (non-edit) statement.
  function _resetConsole() {
    _consoleCliText = '';
    _consoleEditTarget = null;
  }

  // `cardId === 'brackets'` branches removed from both functions below
  // 2026-11 (Track 3, T3.4, Bracket/Template/GTT removal) — the Brackets
  // kind-card no longer exists.
  function _deleteConfirmMessage(/** @type {any} */ row) {
    if (row.kind === 'template') return `Delete token "${row.name}"? Any agent still $ref-ing it will log a warning and skip that reference.`;
    return `Delete agent "${row.name}"? This cannot be undone.`;
  }

  /** @type {{ ask: (opts: any) => Promise<boolean> } | null} */
  let _deleteConfirmRef = $state(null);

  async function deleteRow(/** @type {string} */ cardId, /** @type {any} */ row) {
    const ok = await _deleteConfirmRef?.ask({
      title: 'Delete?',
      message: _deleteConfirmMessage(row),
      confirmLabel: 'Delete',
      cancelLabel: 'Cancel',
      destructive: true,
    });
    if (!ok) return;
    try {
      // 'agents' / 'alerts' / 'templates' — all three are Agent rows
      // (templates = kind='template') deleted via the one unified
      // endpoint (Sprint D2, Agent/Bracket/Template unification phase).
      await deleteAgent(row.slug);
      await loadAgents();
      toast.success(`${row.name}: deleted`);
      if (_expandedRowKey === `${cardId}:${row.id ?? row.slug}`) _expandedRowKey = null;
    } catch (e) {
      toast.error(`Delete failed: ${e.message}`);
    }
  }

  // ── Trade-mode confirm modal ──────────────────────────────────────────
  /** @type {{ ask: (opts: any) => Promise<boolean> } | null} */
  let _liveAgentConfirmRef = $state(null);

  let ws;
  let _wsDestroyed = false;
  let refreshTeardown;
  let simStatusTeardown;

  async function loadAgents() {
    try {
      const data = await fetchAgents();
      agents = data;
    } catch (e) { error = e.message; }
  }

  async function pollSimStatus() {
    try {
      const s = await fetchSimStatus();
      simActive = !!s.active;
      // simActive flows down to LogPanel via the `simScope` prop; LogPanel
      // owns its own polling for the Agent + Simulator tabs and re-fetches
      // on prop change. Page-level event/sim log fetches removed in BF —
      // they wrote to dead state that no part of the template rendered,
      // doubling broker calls for the log endpoints.
    } catch (_) { /* cap flag off — treat as idle */ }
  }

  async function loadAll() {
    loading = true;
    await loadAgents();
    loading = false;
  }

  async function toggle(/** @type {any} */ agent) {
    const next = agent.status === 'inactive' ? 'active' : 'inactive';
    try {
      if (agent.status === 'inactive') await activateAgent(agent.slug);
      else await deactivateAgent(agent.slug);
      toast.success(`${agent.name}: ${next === 'active' ? 'activated' : 'deactivated'}`);
      await loadAgents();
    } catch (e) {
      toast.error(`Toggle failed: ${e.message}`);
    }
  }

  /** Flip the agent's trade mode between paper and live in-place.
   *  Paper → live shows a confirm modal; live → paper flips immediately.
   *  Optimistic update so the chip flips instantly on the slow link. */
  async function toggleTradeMode(/** @type {any} */ agent) {
    const cur = agent.trade_mode || 'paper';
    const next = cur === 'live' ? 'paper' : 'live';
    if (next === 'live') {
      const ok = await _liveAgentConfirmRef?.ask({
        title: 'Set to LIVE mode?',
        message: `<b>${agent.name}</b> — every action this agent fires will hit the real Kite broker (subject to the master <span class="font-mono">execution.paper_trading_mode</span> kill-switch).`,
        danger: true,
        confirmLabel: 'Set LIVE',
        cancelLabel: 'Cancel',
      });
      if (!ok) return;
      applyTradeMode(agent, next);
      return;
    }
    applyTradeMode(agent, next);
  }

  async function applyTradeMode(/** @type {any} */ agent, /** @type {string} */ next) {
    const cur = agent.trade_mode || 'paper';
    // Optimistic update — flip the chip immediately.
    agent.trade_mode = next;
    agents = [...agents];
    try {
      await updateAgent(agent.slug, { trade_mode: next });
      toast.success(`${agent.name}: trade mode → ${next.toUpperCase()}`);
      await loadAgents();
    } catch (e) {
      toast.error(`Trade mode update failed: ${e.message}`);
      // Roll back if the PATCH failed.
      agent.trade_mode = cur;
      agents = [...agents];
    }
  }

  // Sprint C (2026-10, Phase 2 "Automation redesign") — the old in-row
  // Structured-JSON editor (startEdit/saveEdit/saveEventEdit/editForm +
  // every channel-checkbox/tier-pill/blackout-window helper feeding it)
  // is RETIRED. Edit now decompiles a row's JSON straight into the
  // Console tab's CLI text (see `_editRow`/`_consoleEditTarget` below) —
  // giving the already-built decompiler functions their first production
  // caller and fixing the page-switching pain that started this phase.
  // Fields the CLI grammar has no syntax for yet (schedule/cooldown/tier/
  // topic/trade_mode/lifespan_*/debounce_minutes/blackout_windows) are
  // simply not editable from this page anymore — saving via Console only
  // ever sends the fields the grammar CAN express (see
  // `updateConsoleAgent`'s own doc), so those settings are PRESERVED
  // (never reset), just not reachable from a UI control until a future
  // grammar extension covers them.
  // Sprint C note (see comment above): EVENT_CHANNELS/ALERT_CHANNELS and
  // every per-channel-checkbox/log-tag/renderer-picker helper that used
  // to feed the in-row Structured editor are gone — the generic CLI
  // grammar (agents.js) is the only Edit surface now.

  // Global default trade mode — informational "Global: X" display next
  // to the per-agent trade_mode chip on each row.
  let globalDefaultTradeMode = $state('paper');
  async function loadGlobalDefaultTradeMode() {
    try {
      const s = await fetchSetting('execution.default_agent_trade_mode');
      globalDefaultTradeMode = s?.value || 'paper';
    } catch (_) { /* keep last-known value */ }
  }

  // Event-kind row's fixed Renderer field — shown read-only on the row's
  // expanded "view" (no edit control; renderer/condition/slug are fixed
  // at creation). Lazy-loaded the first time an Alerts-card row is
  // expanded.
  /** @type {{key:string, label:string, description?:string}[]} */
  let renderers      = $state([]);
  async function loadRenderers() {
    try {
      const rows = await fetchAgentRenderers();
      renderers = Array.isArray(rows) ? rows : [];
    } catch (_) { /* keep last-known list */ }
  }
  function eventRendererKey(/** @type {any} */ agent) {
    return (agent?.actions || []).find((a) => a?.type === 'render')?.render || null;
  }
  function rendererLabel(/** @type {string|null} */ key) {
    if (!key) return '—';
    return renderers.find((r) => r.key === key)?.label || key;
  }

  /** Detect AI provenance in agent.description and split into chips.
   *  Backend's _compose_ai_description writes the lines:
   *    [AI prompt] <prompt>
   *    [AI why] <why_summary>
   *    <optional remaining description>
   *  We round-trip those into structured fields here. Returns {prompt, why, rest}. */
  function parseAIDescription(/** @type {string|null|undefined} */ desc) {
    const out = { prompt: '', why: '', rest: '' };
    if (!desc) return out;
    const lines = String(desc).split('\n');
    const restLines = [];
    for (const line of lines) {
      if (line.startsWith('[AI prompt] '))      out.prompt = line.slice(12).trim();
      else if (line.startsWith('[AI why] '))    out.why    = line.slice(9).trim();
      else if (line.trim())                     restLines.push(line);
    }
    out.rest = restLines.join('\n').trim();
    return out;
  }

  function connectWS() {
    if (_wsDestroyed) return;
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    ws = new WebSocket(`${proto}//${location.host}/ws/algo`);
    ws.onmessage = (e) => {
      try {
        const evt = JSON.parse(e.data);
        if (evt.event === 'agent_state') {
          const idx = agents.findIndex(a => a.slug === evt.slug);
          if (idx >= 0) agents[idx].status = evt.status;
          agents = [...agents];
        }
        // LogPanel owns its own poll cadence for agent events — pushing
        // a redundant page-level fetch on every WS event wrote to dead
        // state and doubled broker calls without ever rendering the
        // result.
      } catch { /* ignore */ }
    };
    // Without the _wsDestroyed guard, the onClose reconnect schedule
    // survives onDestroy: ws.close() fires onclose, which schedules another
    // connectWS in 3s, whose own onclose schedules another, forever. Closures
    // hold $state alive (agents, agentLog) and the operator pays a permanent
    // background reconnect loop after navigating away from /automation.
    ws.onclose = () => { if (!_wsDestroyed) setTimeout(connectWS, 3000); };
  }

  // LED-style status dots — all routed through the canonical 400-level
  // tokens with /70 alpha so they sit at glass-level brightness instead
  // of the over-saturated solid look the pre-fix mix gave them. (Slice N8.)
  const statusDot = (/** @type {string} */ s) => ({
    active: 'bg-green-400/70', inactive: 'bg-slate-500',
    triggered: 'bg-red-400/70', running: 'bg-amber-400/70',
    cooldown: 'bg-amber-400/40', error: 'bg-red-400',
  }[s] || 'bg-slate-500');

  function channelSummary(/** @type {any[]} */ events) {
    if (!events) return '—';
    return events.filter(e => e.enabled).map(e => e.channel).join(', ');
  }

  /** True when a kind='event' agent's own `events` list is non-empty —
   *  meaning it's pinned off the shared alert routing tree (manual edit,
   *  or pre-SEED_VERSION-3 state) instead of resolving channels live via
   *  alert_routing.py. Scoped to kind='event' only — cycle/threshold
   *  agents always carry their own `events`, that's how they work, not
   *  "pinned". See .claude/PLAN.md Step 5 + the routing-tree migration
   *  docs for context.
   *
   *  `unrouted-alert-catch-all` is excluded — it deliberately keeps a
   *  non-empty `events` by design (the condition-level catch-all, never
   *  tree-routed; see `UNROUTED_ALERT_AGENT` in event_agents.py), so it
   *  is permanently off-tree ON PURPOSE, not "pinned" by an operator
   *  edit — the suffix would be misleading for this one slug. */
  function isPinnedEventAgent(/** @type {any} */ agent) {
    return agent?.kind === 'event' && agent?.slug !== 'unrouted-alert-catch-all'
      && Array.isArray(agent.events) && agent.events.length > 0;
  }
  const PINNED_SUFFIX = ' (pinned — not on routing tree)';

  /** Channels actually shown for "Alert via:" / the Notify icon-strip.
   *  A tree-driven `kind='event'` agent (empty own `events`, the normal
   *  post-SEED_VERSION-3 state for every migrated seeded agent) has no
   *  meaningful stored channel list — the real dispatch channel set is
   *  resolved live by `alert_routing.py` and exposed read-only as
   *  `agent.resolved_channels` (`_event_agent_resolved_channels` in
   *  routes/agents.py). A pinned event agent (non-empty `events`) and
   *  every non-event agent (`cycle`, etc. — these always carry their own
   *  `events`, that's how they work) keep showing their own stored
   *  `events` unchanged — `resolved_channels` is `[]` for anything that
   *  isn't `kind='event'`, and `??` only falls back on a missing field,
   *  never overriding a real stored (possibly empty) list. Display-only;
   *  `editRow`/`decompileAgent` must keep reading raw `events` (passed
   *  straight through from the stored row, never `resolved_channels`) so
   *  a no-op Save never writes the resolved value back and silently forks
   *  the agent off the routing tree (same bug class as the documented
   *  `has_explicit_alert` sticky-false incident). */
  function effectiveChannels(/** @type {any} */ agent) {
    return agent?.kind === 'event' ? (agent.resolved_channels ?? agent.events) : agent?.events;
  }

  /** Map a channel id → single emoji. Used on the agent row for the
   *  notify-icon strip so the operator scans which agents page Telegram
   *  vs which only log silently. Keep glyphs ascii-light so the row
   *  height doesn't jump. */
  const CHANNEL_ICON = {
    telegram:  `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#22d3ee" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>`,
    email:     `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#22d3ee" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="4" width="20" height="16" rx="2"/><polyline points="2,4 12,13 22,4"/></svg>`,
    websocket: `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#22d3ee" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>`,
    log:       `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#22d3ee" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>`,
    // Event-agent channels (EVENT_CHANNELS) — ntfy gets its own bell
    // glyph; telegram_info reuses the telegram paper-plane (same
    // underlying transport, lower-noise routing) so the icon strip
    // stays recognizable without a third distinct shape.
    ntfy:          `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#22d3ee" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>`,
    telegram_info: `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#22d3ee" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>`,
  };
  function enabledChannels(/** @type {any[]} */ events) {
    if (!Array.isArray(events)) return [];
    return events.filter(e => e?.enabled).map(e => e.channel).filter(Boolean);
  }

  // ── Category grouping ────────────────────────────────────────────────────
  // Sprint C (2026-10, Phase 2 "Automation redesign") — the old content-
  // based categorization (`categoryFor`/`groupedAgents`: "Automated
  // Actions"/"Risk Alerts"/"Scheduled Info"/"Custom") and the custom
  // `#group=` drag-and-drop grids (`customGroups`/`_dragStart`/
  // `_dragOver`/`setAgentGroup`/`setTemplateGroup`/`onGridDrop`) are both
  // RETIRED — superseded by the kind-card → per-kind `#group=` tabs →
  // row-list drill-down built above (`_activeCard`/`_activeCardGroups`).
  // Changing a row's group now happens via Edit → decompile → edit the
  // `#group=` meta tag in the Console tab → Save, not by dragging a
  // card between grids.

  async function runInSim(/** @type {any} */ agent) {
    // Call the synthesizer endpoint — the backend builds a scenario from
    // THIS agent's condition tree at call time (no scenarios.yaml entry
    // needed), then starts the sim scoped to just this agent, with
    // suppression and schedule gates bypassed so every tick that matches
    // fires. Flip the log panel to the Simulator tab so the operator sees
    // the tick stream immediately.
    try {
      await startSimForAgent(agent.id);
      logTab = 'simulator';
      toast.info(`Sim started for: ${agent.name}`);
      // LogPanel re-fetches on its own poll once `simScope` flips to true;
      // no page-level kick needed.
    } catch (e) {
      toast.error(`Sim start failed: ${e.message || 'unknown error'}`);
    }
  }

  onMount(() => {
    // Active-tab + ?cli= seeding now lives in the reactive $effect above
    // (Sprint B, 2026-10) so a same-route navigation (not just first
    // mount) keeps working — see that effect's own comment.
    loadAll();
    loadGlobalDefaultTradeMode();
    connectWS();
    pollSimStatus();
    refreshTeardown   = visibleInterval(loadAll, 30000);
    simStatusTeardown = visibleInterval(pollSimStatus, 4000);
    // The Brackets kind-card's template-catalog warm-up was removed
    // 2026-11 (Track 3, T3.4, Bracket/Template/GTT removal).
  });

  onDestroy(() => {
    _wsDestroyed = true;
    if (ws) ws.close();
    refreshTeardown?.();
    simStatusTeardown?.();
  });
</script>

<ConfirmModal bind:this={_liveAgentConfirmRef} />
<ConfirmModal bind:this={_deleteConfirmRef} />

<svelte:head>
  <title>Automation | RamboQuant Analytics</title>
</svelte:head>

<div class="page-header">
  <span class="algo-title-group">
    <h1 class="page-title-chip">
      Automation
      {#if simActive}
        <span class="ml-2 align-middle text-[length:var(--fs-sm)] px-1.5 py-0.5 rounded bg-[var(--c-long-22)] text-[var(--c-long)] border border-[var(--algo-green-border)] font-mono">
          SIMULATOR EVENTS
        </span>
      {/if}
    </h1>
  </span>
  <AlgoTimestamp />
  <span class="ml-auto"></span>
  <span class="page-header-actions">
    <RefreshButton onClick={loadAll} loading={loading} label="agents" />
    <PageHeaderActions />
  </span>
</div>

<!-- Workspace header removed entirely (2026-10, operator request) — no
     title row, no Fullscreen button. The Console/Agents tab strip now
     shares ONE decorated row with the statement-kind dropdown + Trader
     Guide link (relocated from ConsoleTab.svelte), console-only since
     neither is meaningful on the Agents tab. `showControls={false}`
     suppresses CardHeader's whole CardControls cluster (Fullscreen
     included) while `left`/`right` snippets still render — see
     CardHeader.svelte.
     All three controls (tabs, dropdown, Trader Guide link) now live
     together in the SAME `left` zone, in that order (operator: "keep
     order dropdown just after agents tab... make it [Trader Guide] to
     display after the dropdown") — `.ch-left`'s own flex row +
     `align-items: center` + `gap` keeps them tightly adjacent and
     vertically centered as one group, rather than split across left/
     right zones with a spacer pushing them apart. `right` is no longer
     used here. -->
<section class="aw-view">
  <CardHeader showControls={false}>
    {#snippet left()}
      <span class="aw-tabs-in-header"><AutomationTabs value={activeTab} onChange={setActiveTab} /></span>
      <!-- 2026-11-01 (operator: "the dropdown in automation agents tab
           for various agents count can be on the header like in
           console" / "even tra[d]e guide can be a[gents] automation" /
           "on the header") — the kind-dropdown now renders on EITHER
           tab, not console-only. Relocated out of the view body (it
           used to sit above the row grid as its own `.mb-3` block)
           into this header `left` zone, reusing `.aw-kind-select`
           unchanged — no new CSS, the class was already tuned for this
           exact CardHeader context by the console dropdown. Only the
           dropdown's own options/value/handler differ per tab. -->
      {#if activeTab === 'console'}
        <span class="aw-kind-select">
          <Select
            value={_kindHint}
            options={_KIND_OPTIONS.map((k) => ({ value: k, label: _KIND_LABELS[k] }))}
            ariaLabel="Statement kind"
            onValueChange={_pickKind}
          />
        </span>
      {:else}
        <span class="aw-kind-select">
          <Select
            value={_activeCard}
            options={KIND_CARDS.map((card) => ({ value: card.id, label: `${card.label} (${_cardCounts[card.id] ?? 0})` }))}
            ariaLabel="Agent kind"
            onValueChange={selectCard}
          />
        </span>
        <!-- 2026-11-30 (operator: "one more dropdown for active and
             inactive... make active as default") — filters the SAME
             row list the kind-select above already narrowed to one
             card, so it always applies to whichever of Action agent /
             Alert agent is currently selected, never a fixed kind.
             `.aw-status-select` narrows the shared `.aw-kind-select`
             min-width — its longest label ("Inactive") is much shorter
             than the kind-select's own ("Action agent (NN)"), and on a
             narrow mobile viewport this header row already relies on
             `.ch-left`'s `scroll-x` overflow handling (CLAUDE.md: "header
             overflow is absorbed by a shrinking child, never by wrapping
             the row") — a tighter floor here means less of the row needs
             a scroll gesture to read at a glance. -->
        <span class="aw-kind-select aw-status-select">
          <Select
            value={_statusFilter}
            options={STATUS_FILTERS.map((s) => ({ value: s.id, label: s.label }))}
            ariaLabel="Agent status"
            onValueChange={selectStatusFilter}
          />
        </span>
      {/if}
    {/snippet}
    {#snippet right()}
      <!-- 2026-11-01 (operator: "trade guide in automation page" ... "make
           [it] to shift to right edge") — moved out of `left` into `right`.
           `.ch-right` sits after `.ch-middle` (flex: 1 1 0, always present
           even empty), which absorbs all remaining header width, so
           anything in `right` pins to the header's far right edge —
           CardHeader.svelte's own layout, no new CSS needed here. Renders
           on either tab, unchanged from the prior behavior. -->
      {#if activeTab === 'console'}
        <button type="button" class="btn-secondary console-reset-btn" onclick={_resetConsole}
                title="Clear the entry. If editing an agent, stops the edit too.">Reset</button>
      {/if}
      <a href="/automation/guide" title="CLI grammar guide" class="btn-secondary console-guide-btn">Trader Guide</a>
    {/snippet}
  </CardHeader>
  <div class="aw-view-body">
    {#if activeTab === 'console'}
      <ConsoleTab bind:value={_consoleCliText} bind:editTarget={_consoleEditTarget} placeholder={_consolePlaceholder} onResult={_onConsoleResult} />
    {:else}

    <StaleBanner {error} hasData={agents.length > 0} label="Agents" />

<!-- Per-row "view" body — shared across all four kinds. Agents/Alerts/
     Templates all share the Agent-row (`AgentInfo`) condition/events
     shape (a Token's `conditions`/`events` ARE an agent's, per
     template_registry.py's `_tr_fragment_to_agent_fields` — reusing
     `channelSummary` here is not a coincidence, it's the same
     underlying shape). Brackets have their own distinct TP/SL/Wing
     shape, rendered separately below. -->
{#snippet agentRowView(/** @type {any} */ agent)}
  {@const _aiMeta = parseAIDescription(agent.description)}
  {#if _aiMeta.prompt || _aiMeta.why}
    <div class="ai-meta-box">
      <span class="ai-meta-pill" title="Created by AI">✦ AI</span>
      {#if _aiMeta.why}<span class="ai-meta-why">{_aiMeta.why}</span>{/if}
      {#if _aiMeta.prompt}
        <details class="ai-meta-prompt">
          <summary>prompt</summary>
          <span>{_aiMeta.prompt}</span>
        </details>
      {/if}
      {#if _aiMeta.rest}<span class="ai-meta-rest">{_aiMeta.rest}</span>{/if}
    </div>
  {:else if agent.description}
    <!-- 2026-10-31, operator: first pass swapped --c-muted (#7e97b8, 4.08:1)
         for --text-lo (#90a2b2, 4.66–5.45:1) for WCAG contrast — still not
         bright enough per operator follow-up ("not visible clearly ...
         use the other white text in logs, and use the same color").
         --text-primary is the literal #ffffff LogPanel's own .log-row base
         text already uses (app.css: --text-primary = var(--algo-slate) =
         #ffffff) — reusing that token instead of introducing a new one. -->
    <div class="text-[length:var(--fs-md)] text-[var(--text-primary)] italic mt-1.5 mb-1">{agent.description}</div>
  {/if}

  <div class="text-[length:var(--fs-sm)] text-[var(--c-muted)] mt-2 mb-1 flex items-center flex-wrap gap-x-2 gap-y-0.5">
    <span class="text-[var(--c-muted)]">Alert via:</span> <span>{channelSummary(effectiveChannels(agent))}{isPinnedEventAgent(agent) ? PINNED_SUFFIX : ''}</span>
    {#if agent.is_builtin_event}
      <span class="topic-badge" title="Built-in — one of the 23 code-seeded event agents (event_agents.py); not operator-authored">Built-in</span>
    {/if}
    {#if agent.tier && agent.tier !== 'medium'}
      <span class={'tier-badge tier-badge-' + agent.tier} title="Severity tier — drives topic-scoped suppression in run_cycle.">{agent.tier}</span>
    {/if}
    {#if agent.topic && agent.topic !== 'general'}
      <span class="topic-badge" title="Agents sharing a topic get cross-suppressed by tier.">{agent.topic}</span>
    {/if}
    {#if agent.kind === 'event'}
      <span class="topic-badge" title="Fixed render template, set at creation.">renderer: {rendererLabel(eventRendererKey(agent))}</span>
    {/if}
  </div>

  {#if agent.kind !== 'template'}
    <div class="preview-section-label mt-2">Actions</div>
    {#if agent.actions && agent.actions.length}
      <div class="space-y-1">
        {#each agent.actions as a}
          <div class="preview-action">
            <span class="preview-action-type" role="button" tabindex="0"
              data-testid="agent-action-type"
              onclick={() => _onActionTypeClick(a.type)}
              onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); _onActionTypeClick(a.type); } }}
            >{a.type || '?'}</span>
            {#if a.params && Object.keys(a.params).length}
              <!-- Click-to-describe (.claude/PLAN.md, Part 2) — each
                   top-level JSON key becomes its own clickable span;
                   everything else (braces/quotes/values/nested content)
                   stays plain text, preserving the exact JSON.stringify
                   look. -->
              <!-- `{#if i > 0}{'\n'}{/if}` PREFIXES a newline before every
                   line except the first (an explicit `{'\n'}` EXPRESSION,
                   not a literal newline char in the markup — the latter
                   is trimmed away as insignificant whitespace, which is
                   exactly what tripped svelte-check's own "Empty block"
                   warning here), rather than suffixing one after every
                   line including the last — reconstructs the original
                   `JSON.stringify` text byte-for-byte (no spurious
                   trailing blank line). -->
              <pre class="preview-action-params">{#each _paramJsonLines(a.params) as line, i}{#if i > 0}{'\n'}{/if}{#if line.clickable}{line.indent}<span
                    class="preview-action-param-key"
                    role="button" tabindex="0"
                    data-testid="agent-param-key"
                    onclick={() => _onParamKeyClick(a.type, line.key)}
                    onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); _onParamKeyClick(a.type, line.key); } }}
                  >"{line.key}"</span>:{line.rest}{:else}{line.text}{/if}{/each}</pre>
            {/if}
          </div>
        {/each}
        {#if _paramDescResult}
          <div class="preview-action-desc" data-testid="agent-param-desc">
            <span class="preview-action-desc-name">{_paramDescResult.name}</span>
            {#if _paramDescResult.description}
              <span class="preview-action-desc-text">{_paramDescResult.description}</span>
            {/if}
          </div>
        {/if}
      </div>
    {:else}
      <div class="text-[length:var(--fs-sm)] text-[var(--c-muted)] italic">alert-only (no actions)</div>
    {/if}
  {/if}

  {#if agent.tags && agent.tags.length}
    <div class="preview-section-label mt-2">Tags</div>
    <div class="flex flex-wrap gap-1">
      {#each agent.tags as t}<span class="topic-badge">{t}</span>{/each}
    </div>
  {/if}

  <div class="flex items-center justify-between text-[length:var(--fs-xs)] text-[var(--c-muted)] mt-2">
    <span>
      Last fire: {agent.last_triggered_at ? logTime(new Date(agent.last_triggered_at)) : '—'}
      {#if agent.kind !== 'template'}
        <span class="mx-1">|</span>
        Count: {agent.trigger_count}{#if agent.lifespan_type === 'n_fires' && agent.lifespan_max_fires}/{agent.lifespan_max_fires}{/if}
        <span class="mx-1">|</span>
        Cooldown: {agent.cooldown_minutes}m
        <span class="mx-1">|</span>
        Scope: {agent.scope}
      {/if}
      {#if agent.kind !== 'event' && agent.kind !== 'template'}
        <span class="mx-1">|</span>
        Mode: {(agent.trade_mode || 'paper').toUpperCase()}
        <span class="opacity-60">(global: {globalDefaultTradeMode.toUpperCase()})</span>
      {/if}
      {#if lifespanChip(agent)}
        {@const _lc = lifespanChip(agent)}
        <span class="mx-1">|</span>
        <span class={'lifespan-chip lifespan-chip-' + _lc.color} title={_lc.tooltip}>{_lc.label}</span>
      {/if}
    </span>
  </div>
{/snippet}

<!-- `bracketRowView` snippet removed 2026-11 (Track 3, T3.4, Bracket/
     Template/GTT removal) — the Brackets kind-card no longer exists. -->

<!-- 2026-10-12 (revised, supersedes Sprint C's kind-count-card → per-kind
     #group= tabs → row-list drill-down) — exactly one kind is active at
     a time, and the row list for the active kind renders directly below.
     Group tabs are gone; each row shows its own `group` as a tag instead,
     and rows are sorted by group (`_sortedActiveCardRows`).

     2026-10-31 (operator: "removing the pills under agents tabs and use
     the same dropdown with orders removed in dropdown") replaced the
     3-pill row with a `Select` dropdown, right here in the body.

     2026-11-01 (operator: "the dropdown ... can be on the header like
     in console") relocated that SAME dropdown out of the body entirely
     — it now lives in the CardHeader `left` snippet above (see the
     comment there), alongside the Trader Guide link. Nothing renders
     here anymore; this comment stays as the history of why the dropdown
     isn't in the body despite `_activeCard`/`selectCard` still being
     defined further up this file. -->

  <div class="page-grid agent-group-grid mt-2" role="list">
    {#each _sortedActiveCardRows as row (row.id ?? row.slug)}
      {@const _rowKey = `${_activeCard}:${row.id ?? row.slug}`}
      {@const isOpen = _expandedRowKey === _rowKey}
      <div class="algo-status-card {row.status === 'triggered' ? 'animate-pulse' : ''}"
           data-status={row.status ?? (row.is_active ? 'active' : 'inactive')} role="listitem" style="padding: 0">
        <div role="button" tabindex="0" aria-expanded={isOpen}
             onclick={() => toggleRowView(_rowKey)}
             onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleRowView(_rowKey); } }}
             class="w-full flex flex-col gap-0.5 px-2 py-1 text-left cursor-pointer select-none">
        <div class="flex items-center gap-2">
          {#if _activeCard === 'agents' || _activeCard === 'alerts'}
            <span class="w-2 h-2 rounded-full {statusDot(row.status)} flex-shrink-0"></span>
          {/if}
          <span class="flex-1 min-w-0 flex flex-col leading-tight">
            <span class="text-[length:var(--fs-sm)] text-[var(--c-action)] truncate">{row.name}</span>
          </span>
          <DisclosureChevron open={isOpen} ariaLabel={isOpen ? 'Collapse row' : 'Expand row'} />
        </div>
        <!-- Collapsed-state detail row (2026-10-12, operator: "make agent
             row card styling similar to order card styling... name, group
             and short description") — originally reused the SAME `.log-chip`
             class OrderCard.svelte's own chip row uses (app.css, shared
             across log/orders/notification surfaces), so a collapsed agent
             row read with the same density/chrome as a collapsed order
             row. Background/border removed (2026-10-29, operator: "remove
             background and border [from the] off-white agent description
             text") — `.log-chip`'s navy gradient + sky border is tuned for
             a genuinely chip-like key:value tag (order side/qty/account),
             not a free-text sentence; plain muted/italic text here instead,
             matching the EXPANDED view's own description styling
             (line ~826) so collapsed and expanded read consistently. Scoped
             to this one usage — `.log-chip` itself is untouched, still used
             verbatim by OrderCard.svelte and LogPanel.svelte. Expand/
             collapse-on-click behavior itself is unchanged — only the
             collapsed view shows more.

             Group folded into the description text as a trailing
             `#group:name` tag (2026-10-12, operator: "instead of having
             a separate group button... put it in the description, as
             #group: at the end of the description. this will reduce
             space wastage") — replaces the earlier standalone "group:"
             chip. Only appends the tag for a REAL custom group (an
             ungrouped row shows nothing extra, which is the actual
             space-saving — tagging every row "#group:Ungrouped" would
             be more noise, not less). The whole row is omitted only
             when there's neither a description nor a group. -->
        {#if row.description || row.group}
          <div class="flex flex-wrap items-center gap-y-1 px-2 pb-1">
            <!-- 2026-10-31, operator: "the off white text description in
                 agent is not clearly visible" (first pass: --c-muted ->
                 --text-lo), then "still not visible clearly ... use the
                 other white text in logs" — see the matching fix on the
                 expanded view's description above for the full rationale. -->
            <span class="aw-row-desc text-[length:var(--fs-md)] text-[var(--text-primary)] italic" title={row.description || ''}>{row.description}{row.description && row.group ? ' ' : ''}{row.group ? `#group:${row.group}` : ''}</span>
          </div>
        {/if}
        </div>

        {#if isOpen}
          <div class="px-2 pb-2 border-t" style="border-top-color: rgba(126,151,184,0.10)">
            <!-- 2026-10-13 (operator: declutter the collapsed row) — the
                 notify-channel icons, trade-mode L/P toggle, and ON/OFF
                 toggle are action/detail controls, not identity, so they
                 now live here (expanded view only) instead of cluttering
                 the always-visible collapsed row above. Same gating as
                 before (template rows never get trade-mode/ON-OFF). -->
            <div class="flex items-center justify-end gap-2 pb-2">
              {#if _activeCard === 'agents' || _activeCard === 'alerts'}
                <span class="agent-row-icons" title={'Notify: ' + (enabledChannels(effectiveChannels(row)).join(', ') || 'none') + (isPinnedEventAgent(row) ? PINNED_SUFFIX : '')}>
                  {#each enabledChannels(effectiveChannels(row)) as ch (ch)}
                    <span class="agent-notify-ico" aria-label={ch}>{@html CHANNEL_ICON[ch] || '•'}</span>
                  {/each}
                </span>
              {/if}
              {#if _activeCard === 'agents' && row.kind !== 'template'}
                <button type="button"
                  onclick={(e) => { e.stopPropagation(); toggleTradeMode(row); }}
                  title={`Trade mode: ${(row.trade_mode || 'paper').toUpperCase()} — click to flip (paper ↔ live)`}
                  class="text-[length:var(--fs-xs)] px-1.5 py-0 rounded font-bold border flex-shrink-0
                    {(row.trade_mode || 'paper') === 'live'
                      ? 'bg-red-500/15 text-red-400 border-red-500/40'
                      : 'bg-[var(--algo-sky-bg)] text-[var(--algo-sky)] border-sky-500/40'}">
                  {(row.trade_mode || 'paper') === 'live' ? 'L' : 'P'}
                </button>
              {/if}
              {#if (_activeCard === 'agents' || _activeCard === 'alerts') && row.kind !== 'template'}
                <button type="button"
                  onclick={(e) => { e.stopPropagation(); toggle(row); }}
                  class="text-[length:var(--fs-xs)] px-1.5 py-0 rounded font-medium border flex-shrink-0
                    {row.status !== 'inactive'
                      ? 'bg-green-500/15 text-[var(--algo-green)] border-green-500/40'
                      : 'bg-slate-700/40 text-slate-400 border-slate-500/30'}">
                  {row.status !== 'inactive' ? 'ON' : 'OFF'}
                </button>
              {/if}
            </div>
            {@render agentRowView(row)}
            <div class="flex items-center justify-end gap-3 text-[length:var(--fs-xs)] mt-2">
              {#if (_activeCard === 'agents' || _activeCard === 'alerts') && !isDemo && row.kind !== 'template'}
                <button type="button" onclick={(e) => { e.stopPropagation(); runInSim(row); }}
                  title="Dry-fire this agent in the Simulator (bypasses schedule / cooldown / baseline)"
                  class="text-[var(--c-long)] hover:underline">Run in Simulator</button>
              {/if}
              <button type="button" onclick={(e) => { e.stopPropagation(); editRow(_activeCard, row); }}
                class="text-[var(--c-action)] hover:underline">Edit</button>
              {#if !(row.is_system) && !(row.is_builtin_event)}
                <button type="button" onclick={(e) => { e.stopPropagation(); deleteRow(_activeCard, row); }}
                  class="text-[var(--c-short)] hover:underline">Delete</button>
              {/if}
            </div>
          </div>
        {/if}
      </div>
    {/each}
    {#if !_sortedActiveCardRows.length}
      <div class="text-[length:var(--fs-sm)] text-[var(--c-muted)] italic">No rows in this card.</div>
    {/if}
  </div>

    {/if}
  </div>
</section>

<style>
  /* Mobile: the bare section heading sits directly in .algo-content
     (padding-left: 0 on mobile) — indent it to match the cards beside it. */
  @media (max-width: 640px) {
    .section-heading { padding-left: 0.7rem; }
  }

  /* ── Console/Agents tab-strip card — wraps the CardHeader (tabs +
     kind-dropdown/Guide link) and whichever sub-view is active. No
     Fullscreen control here (Workspace header removed, 2026-10 operator
     request) — plain flex column, no `.fs-card-on`/`.fs-content-fill`. */
  .aw-view {
    display: flex;
    flex-direction: column;
  }
  .aw-view-body {
    display: flex;
    flex-direction: column;
    min-height: 0;
  }
  /* Guide link + kind-select — RE-TARGETED 2026-10-31 (operator, three
     follow-ups in one ask): (1) "make orders dropdown in automation look
     similar size and format like all accounts dropdown in pulse page",
     (2) "make orders dropdwon and trade guide element of same height and
     vertical alaignement", (3) "They should be aligned tab text too."
     This SUPERSEDES the 2026-10-15 "match the Orders CLI tab" anchor
     below — the reference control is now Pulse's AccountMultiSelect
     (`AccountMultiSelect.svelte` → `MultiSelect.svelte`'s
     `.rbq-multi-trigger`), not `.oes-cli-guide-link`.
     `MultiSelect.svelte`'s trigger (`min-height: 1.55rem; padding:
     0.25rem 0.5rem 0.25rem 0.4rem; border-radius: 3px; font-size: var(
     --fs-sm);`) is already BYTE-FOR-BYTE identical to `Select.svelte`'s
     own unoverridden `.rbq-select-trigger` default — both components
     share one box-model convention by design. So "look like Pulse's
     dropdown" is the SAME target as "use Select's own natural size" —
     confirmed via direct source comparison (Select.svelte lines
     260-285 vs MultiSelect.svelte lines 191-208) and a sandboxed
     box-model replay (border-box, --fs-sm 0.6rem, min-height 1.55rem
     → renders 24.796875px, vs the previous 1.7rem-floor renders
     27.1875px — this page's own live rendering before this change,
     confirming the floor value governs almost exactly). Pulse's own
     AccountMultiSelect could not be measured live in this dev checkout
     (no broker accounts configured in `_knownBrokerAccounts`, so
     `availableAccounts` stays empty and the picker never mounts) — this
     is a source-derived reference, not a fresh live DOM capture of
     Pulse itself.
     Former 1.7rem floor dropped to 1.55rem on both elements below.
     `max(1.55rem, var(--toolbar-h))` — not a bare 1.55rem — because
     `--toolbar-h` (the SAME SSOT height AutomationTabs' own `.algo-tab`
     already floors at) steps up to 28px at the ≤600px breakpoint
     (app.css), while 1.55rem stays a flat 24.8px. A bare 1.55rem would
     make the dropdown/Guide link SHORTER than the tab strip on mobile —
     `max()` keeps all three locked together at both breakpoints: 24.8px
     desktop (0.8px above the tab's own 24px — within the file's
     existing 1-2px tolerance), 28px mobile (exact tab match). Colors,
     the inside-shade fill, the width, and the horizontal ordering are
     UNCHANGED per this round's explicit scope — only height/padding/
     alignment move. Width stays 5.4rem (narrower than Pulse's 7rem
     reference) and the background stays the white-fill override (Pulse
     uses its own navy gradient) — both flagged as open items, not
     touched here; the operator's three messages this round named height
     and vertical alignment only. */
  .console-guide-btn {
    display: inline-flex;
    align-items: center;
    white-space: nowrap;
    text-decoration: none;
    min-height: max(1.55rem, var(--toolbar-h));
    padding: 0 0.6rem;
    font-size: var(--fs-sm);
    box-sizing: border-box;
  }
  /* 2026-11-06 — Console-tab header Reset button. Same height/padding
     floor as .console-guide-btn (its header neighbor) so the two sit
     flush; margin-right separates it from Guide since both now live in
     the same `right` snippet zone. */
  .console-reset-btn {
    display: inline-flex;
    align-items: center;
    white-space: nowrap;
    min-height: max(1.55rem, var(--toolbar-h));
    padding: 0 0.6rem;
    font-size: var(--fs-sm);
    box-sizing: border-box;
    margin-right: 0.4rem;
  }
  /* Scopes the shared $lib/Select.svelte's trigger to the SAME floor
     as .console-guide-btn above. Select.svelte has no `class`/style
     passthrough prop, so this is scoped via the wrapping <span> in the
     markup rather than touching the shared component (narrower blast
     radius — Select is also used on /admin/settings).
     2026-10-15 — operator follow-up: width reduced 20% from the first
     pass's 7.5rem (still comfortably fits "Bracket", the longest kind
     label) down to 6rem; "it is touching the lower border of the
     header" — the trigger's own then-1.7rem min-height left only ~1px
     clearance from the header's 1px bottom border at the then-28.1875px
     row height (confirmed live) — a 1px vertical margin gave real
     breathing room at that height. Now that the floor has dropped to
     1.55rem (2026-10-31, see the comment above), there is MORE
     clearance than before by construction — the 1px margin is no
     longer strictly load-bearing, but is left in place unchanged since
     this round's ask was height/alignment, not margin; margin-right
     still adds the requested gap before the Trader Guide link (separate
     from `.ch-left`'s own smaller `--ch-gap` default, which otherwise
     spaces every header child identically). */
  .aw-kind-select {
    display: inline-flex;
    /* 2026-10-17 (operator: "add a slight background... reduce its width
       by 10%", then: "dropdown and trade guide should be of same height
       ... dropdown box needs a shaded background to differentiate it
       from trade guide") — min-width trimmed 6rem -> 5.4rem. */
    min-width: 5.4rem;
    margin: 1px 0.5rem 1px 0;
    border-radius: 4px;
  }
  /* 2026-11-30 — status-select's own labels (Active/Inactive/All) never
     need the kind-select's wider floor (tuned for "Action agent (NN)");
     all styling below this still targets `.aw-kind-select` and applies
     here too, since this span carries both classes.
     Widened 3.6rem -> 4.6rem same day (operator: "mobile active,
     inactive filter width wise small") — 3.6rem truncated "Inactive"
     too aggressively on mobile; the header row's own `.ch-left`
     scroll-x already absorbs any overflow this causes, so widening
     here costs nothing on narrow viewports.
     4.6rem -> 5rem (2026-12-01 audit fix) — 4.6rem was STILL short:
     this `min-width` floors the OUTER span, but the clip is inside the
     `.rbq-select-trigger` (Select.svelte) — "Inactive"'s own glyph
     width (46px, measured via `label.scrollWidth`) plus the trigger's
     horizontal padding (`0.25rem 0.5rem 0.25rem 0.4rem` ≈ 14.4px), the
     label/caret flex `gap: 0.5rem` (8px), and the caret glyph itself
     (~8px) add up to ~76.6px of REQUIRED trigger width — 4.6rem (73.6px)
     landed ~3px short, which is exactly the ~5px of clipped text the
     prior "OPEN DEFECT" comment (since removed, see
     automation_status_select_mobile_width_2026_11_30.spec.js) measured.
     5rem (80px) was confirmed via real `label.scrollWidth <=
     label.clientWidth` measurement on mobile-portrait, mobile-landscape,
     AND chromium-desktop, for all three option labels (All/Active/
     Inactive) — not just visually. */
  .aw-status-select {
    min-width: 5rem;
  }
  .aw-kind-select :global(.rbq-select-trigger) {
    /* `height` (not `min-height`) — hard-caps the trigger at the same
       floor as .console-guide-btn even if the caret glyph's own font
       metrics (0.85rem via --fs-xl, see Select.svelte) render taller
       than the label text in some browser/font combo, which
       `min-height` alone can't prevent (operator: "dropdown button
       height... looks little taller than trade guide") — same defensive
       reasoning as 2026-10-17, just retargeted to the new floor below. */
    height: max(1.55rem, var(--toolbar-h));
    min-height: max(1.55rem, var(--toolbar-h));
    /* 2026-10-31 — padding restored to Select's own natural vertical
       value (0.25rem top/bottom, was 0 before this round) so the
       trigger's internal spacing reads like Pulse's AccountMultiSelect
       "format", not just its height. Harmless under the `height:`
       hard-cap above — content (0.25rem × 2 padding + 1px border × 2 +
       ~11.5px text line-height ≈ 14.5px used) stays well inside the
       24.8px/28px floor at both breakpoints. */
    padding: 0.25rem 0.5rem 0.25rem 0.4rem;
    box-sizing: border-box;
    /* 2026-10-17 follow-up (operator: "you added shade around it. i
       want shade inside the dropdown which looks like a button... remove
       shade around it") — the previous pass used an outer box-shadow
       HALO on `.aw-kind-select` (painted OUTSIDE the trigger's own
       layout box, like a glow ring around it) specifically so the
       wrapper's rendered height stayed byte-for-byte identical to
       `.console-guide-btn`'s. That approach read as a halo AROUND the
       control, not a fill INSIDE it — removed entirely (see above).
       Replaced with a lighter background-color directly on the trigger
       itself: a `background-color`/`background` override never changes
       box-model height (unlike the earlier padding-based attempt this
       whole thread started from), so the same-height-as-Guide invariant
       holds without needing the halo trick at all. The trigger's base
       navy gradient (Select.svelte's `.rbq-select-trigger`) is close
       enough in tone to the dark CardHeader that it read as flush/
       invisible — this lighter fill is what actually differentiates the
       control AND reads as "a button" (a real inside fill, not just an
       outline like the Guide link's own transparent/border-only style).
       2026-10-31: kept unchanged — this round's ask is height/alignment
       only, not color (see comment above).
       2026-12-02 — moved to the shared `--select-trigger-fill-dark`
       token (app.css) so this exact fill can be reused by other
       dropdowns needing the same treatment, instead of re-deriving it
       locally (operator: "design using common css as much as
       possible"). Same literal value, no visual change here. */
    background: var(--select-trigger-fill-dark);
  }
  /* 2026-10-15 — operator: "I want trader guide and dropdown control in
     console/agents tab header to be aligned with tab text, increasing
     the height of the header like ticket/chain/cli tab header." Live
     measurement found the CONSOLE/AGENTS tab text sitting flush to the
     TOP of `.ch-left` (not vertically centered with Select/Guide, which
     DO correctly center via `.ch-left`'s own `align-items: center`) —
     root cause: `AutomationTabs.svelte`'s `.aw-tabs-wrap` carries
     `margin: 0 0 0.6rem 0` (meant for page-body spacing below the strip
     in its original standalone usage), and that bottom margin is
     counted as part of the flex item's cross-axis box here, consuming
     almost the entire gap `align-items: center` would otherwise use to
     push the wrapper down — leaving it pinned near the top instead.
     Zeroing the margin ONLY in this CardHeader context (not touching
     the shared component) lets `align-items: center` center the tab
     strip the same way it already centers Select/Guide, matching the
     Orders Ticket/Chain/CLI tab row's own reference behavior (confirmed
     live: tab text center there already matches LTP/CHASE center
     exactly).
     2026-10-31 — operator's 3rd follow-up this round ("They should be
     aligned tab text too") re-confirmed this still holds after the
     Select/Guide floor dropped from 1.7rem to 1.55rem (see the comment
     above `.console-guide-btn`): centering is driven entirely by
     `.ch-left`'s own `align-items: center` across all three children,
     independent of each child's own natural height, so no NEW override
     was needed here — `AutomationTabs.svelte`'s `.algo-tab` floors at
     the shared `--toolbar-h` token (24px desktop / 28px mobile), which
     this round's `max(1.55rem, var(--toolbar-h))` on Select/Guide was
     deliberately chosen to track, so the three stay close in height at
     both breakpoints without touching the tab's own CSS (a global SSOT
     used by chart toolbars elsewhere — out of scope to edit here). */
  .aw-tabs-in-header {
    display: inline-flex;
  }
  .aw-tabs-in-header :global(.aw-tabs-wrap) {
    margin: 0;
  }
  /* ── Agent group grid — uses canonical .page-grid for layout ───────
     Overrides auto-fill with a fixed 2-column layout on desktop so each
     row card takes exactly half the row width. Child overflow fix:
     `min-width: 0` lets the track honour `1fr` and allows inner overflow
     guards (word-break, overflow-x) to engage. Sprint C (2026-10) reuses
     this SAME class for every kind's row list (agents/alerts/brackets/
     templates) — previously Agents-only, with a separate
     `.automation-mini-grid` for Brackets/custom groups (removed, no
     longer needed now there's one row-list shape per kind).

     2026-11-03, operator: "edit and other buttons are sometimes hidden
     behind other cards" + "make agents page... look better" — the
     former `max-height: 32rem; overflow-y: auto` turned this grid into
     a SEPARATE, nested scroll region from the page's own scroll, with
     no visible scrollbar affordance signaling it. Confirmed via live
     measurement: with 23 real agents, the grid's `scrollHeight`
     (unexpanded) already exceeded its 512px `clientHeight`, so it was
     ALREADY clipping even before any card was expanded. Expanding a
     card near that boundary pushed its own Edit/Delete footer past the
     clipped edge — not behind another card, but invisible inside a
     scroll area the operator had no reason to suspect existed. No
     other list surface in this app uses this nested-scroll-cap pattern
     (checked app.css) — removed so this grid grows with its content
     and the PAGE scrolls it, the same as every other list page. */
  .agent-group-grid {
    grid-template-columns: repeat(2, 1fr);
  }
  @media (max-width: 768px) {
    .agent-group-grid { grid-template-columns: 1fr; }
  }
  .agent-group-grid > * {
    min-width: 0;
    max-width: 100%;
  }

  /* ── Kind selector (2026-10-31) — the 3-pill row (count-card-per-kind,
     Sprint C/2026-10-11/2026-10-12/2026-10-13 per-kind color decoration)
     is gone — see the operator comment at the markup's own call site
     above. One `Select` dropdown now owns this, sharing `.aw-kind-select`
     with the Console tab's statement-kind selector (defined where that
     CardHeader markup lives, earlier in this file). No per-kind color
     decoration survives the move — the dropdown trigger is one neutral
     control, like every other Select on this page. */

  /* ── Agent row card chrome — matches agent-templates' .frag-row look
     (same literal gradient/border/radius) for visual parity across the
     two automation sub-pages. Scoped to this component only — the shared
     global .algo-status-card in app.css (used on 9+ other pages) is
     untouched; [data-status="..."] variants there only set --st-fg/
     --st-bg/--st-border for the nested .algo-status-pill badge, never
     the card container's own background/border, so no conflict. */
  .algo-status-card {
    background: linear-gradient(180deg, #0f1729 0%, #0a1020 100%);
    /* 0.10 (matching agent-templates' .frag-row) read as near-invisible
       against this dark gradient — originally bumped to --card-divider's
       pre-2026-10-13-round-2 value (0.20) so each row's edge is actually
       perceptible while staying subtle. Pinned to that literal 0.20 value
       directly (rather than `var(--card-divider)`, now 0.40 after the
       round-2 CardHeader-contrast bump) so this row chrome keeps the
       exact subtlety it was tuned for — do NOT repoint this back to
       var(--card-divider), that would make every agent row's edge nearly
       as strong as the kind-count-card borders above, which isn't the
       look this was tuned for. */
    border: 1px solid rgba(126, 151, 184, 0.20);
    border-radius: 0.3rem;
    overflow: hidden;
    transition: border-color 0.08s;
  }
  .algo-status-card:hover { border-color: rgba(251,191,36,0.25); }

  /* ── Per-row status border accent (2026-10) — real agent status
     vocabulary (statusDot(), above): active/inactive/triggered/running/
     cooldown/error. Brackets/Templates rows carry no native `status`
     field; the markup falls back to is_active → 'active'/'inactive' so
     every kind gets a color. Distinct from app.css's shared
     [data-status] block (sets --st-fg/--st-bg/--st-border for the
     nested .algo-status-pill badge used by OrderBook/OrderCard — never
     a border) — this is a LOCAL border-only override, scoped to this
     file, reusing the same existing palette tokens. `border-left`
     (not the full border) preserves the flat gradient background +
     thin divider while giving each row a readable at-a-glance accent,
     matching the decoration level of OrderBook.svelte's
     .ob-sc[data-status] chips. */
  .algo-status-card[data-status="active"]    { border-left: 3px solid var(--algo-green-border); }
  /* Pinned to the same 0.20 literal as .algo-status-card's own base
     border above (not var(--card-divider), now 0.40 post-round-2) —
     "inactive" is meant to read as "same neutral edge color as the rest
     of the card, just a touch thicker," not a visibly different shade
     on the left edge only. */
  .algo-status-card[data-status="inactive"]  { border-left: 3px solid rgba(126, 151, 184, 0.20); }
  .algo-status-card[data-status="running"]   { border-left: 3px solid var(--algo-amber-border); }
  .algo-status-card[data-status="cooldown"]  { border-left: 3px solid var(--algo-amber-border-soft); }
  .algo-status-card[data-status="triggered"],
  .algo-status-card[data-status="error"]     { border-left: 3px solid var(--algo-red-border); }

  /* Notify-channel icon strip on each agent row — sits between the
     name and the trade-mode / ON-OFF cluster on the right. Single
     consistent palette (sky-300 at low alpha) so all controller-style
     icons (notify, chevron, refresh, fullscreen) read as one family. */
  .agent-row-icons {
    display: inline-flex;
    align-items: center;
    gap: 0.15rem;
    flex-shrink: 0;
  }
  .agent-notify-ico {
    font-size: var(--fs-md);
    line-height: 1;
    opacity: 0.85;
    filter: grayscale(0.4);
  }
  /* AI-provenance meta box on the expanded agent row.
     Shows the violet "✦ AI" pill, the LLM's why_summary, and a
     foldable prompt details element. Uses --algo-ai color palette. */
  .ai-meta-box {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 0.4rem;
    margin: 0.4rem 0 0.5rem;
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
  }
  .ai-meta-pill {
    border: 1px solid rgba(167,139,250,0.45);
    background: rgba(167,139,250,0.10);
    color: var(--algo-ai);
    padding: 0.08rem 0.4rem;
    border-radius: 3px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    flex-shrink: 0;
  }
  .ai-meta-why { color: var(--algo-slate-muted); flex: 1 1 8rem; min-width: 0; }
  .ai-meta-prompt { font-size: var(--fs-sm); color: var(--algo-muted); }
  .ai-meta-prompt summary { cursor: pointer; color: #a78bfa; }
  .ai-meta-prompt summary:hover { color: #c4b5fd; }
  .ai-meta-prompt span {
    display: block;
    margin-top: 0.2rem;
    color: var(--algo-slate-muted);
    background: rgba(167,139,250,0.06);
    padding: 0.3rem 0.5rem;
    border-left: 2px solid #a78bfa;
    border-radius: 2px;
  }
  .ai-meta-rest { color: var(--algo-slate-muted); font-style: italic; flex-basis: 100%; }

  /* Live-preview styling — compact, dense, matches algo dark palette. */
  .agent-preview {
    font-size: var(--fs-md);
    color: var(--algo-slate);
    border-left: 1px dashed rgba(255,255,255,0.08);
    padding-left: 0.75rem;
  }
  .preview-heading {
    font-size: var(--fs-xs);
    letter-spacing: 0.1em;
    text-transform: uppercase;
    color: var(--algo-muted);
    margin-bottom: 0.5rem;
  }
  .preview-header { margin-bottom: 0.5rem; }
  .preview-title { font-weight: 700; color: var(--c-action); font-size: var(--fs-xl); }
  .preview-desc  { font-style: italic; color: var(--algo-slate-muted); font-size: var(--fs-sm); margin-top: 0.1rem; }
  .preview-meta  { font-size: var(--fs-xs); color: var(--algo-muted); margin-top: 0.2rem; }
  .preview-sep   { margin: 0 0.35rem; color: var(--algo-muted)40; }
  .preview-section-label {
    font-size: var(--fs-xs);
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--c-action);
    margin: 0.65rem 0 0.3rem;
    border-bottom: 1px solid rgba(251,191,36,0.15);
    padding-bottom: 0.1rem;
  }
  .preview-muted { color: var(--algo-muted); font-style: italic; }
  .preview-error {
    color: var(--c-short);
    background: var(--c-short-10);
    border: 1px solid rgba(248,113,113,0.35);
    padding: 0.3rem 0.5rem;
    border-radius: 4px;
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
  }
  /* Nested node pattern — indent on the left, operator badge at top, children below */
  :global(.tree-node) {
    border-left: 2px solid rgba(255,255,255,0.12);
    padding: 0.15rem 0 0.15rem 0.5rem;
    margin: 0.15rem 0;
  }
  :global(.tree-node-all) { border-left-color: var(--c-long); }
  :global(.tree-node-any) { border-left-color: var(--c-action); }
  :global(.tree-node-not) { border-left-color: var(--c-short); }
  :global(.tree-op) {
    font-size: var(--fs-xs);
    letter-spacing: 0.12em;
    text-transform: uppercase;
    font-weight: 700;
    color: inherit;
    margin-bottom: 0.1rem;
  }
  :global(.tree-node-all .tree-op) { color: var(--c-long); }
  :global(.tree-node-any .tree-op) { color: var(--c-action); }
  :global(.tree-node-not .tree-op) { color: var(--c-short); }
  :global(.tree-children) { padding-left: 0.25rem; }
  :global(.tree-leaf) {
    font-size: var(--fs-sm);
    background: rgba(125,211,252,0.08);
    border: 1px solid rgba(125,211,252,0.2);
    color: var(--algo-slate);
    padding: 0.15rem 0.4rem;
    border-radius: 3px;
    margin: 0.15rem 0;
    display: inline-block;
    max-width: 100%;
    word-break: break-word;
    overflow-wrap: anywhere;
  }
  .preview-chip {
    font-size: var(--fs-sm);
    padding: 0.1rem 0.4rem;
    border-radius: 3px;
    border: 1px solid;
    font-family: var(--font-numeric);
  }
  .chip-on  { background: rgba(74,222,128,0.15);  color: var(--c-long); border-color: rgba(74,222,128,0.4); }
  .chip-off { background: rgba(180,200,230,0.08); color: var(--algo-muted); border-color: rgba(180,200,230,0.2); }
  .preview-action {
    background: rgba(251,191,36,0.06);
    border: 1px solid rgba(251,191,36,0.2);
    border-radius: 3px;
    padding: 0.3rem 0.4rem;
  }
  /* 2026-11-03 — now clickable (see `_onActionTypeClick`), same dotted-
     underline convention as `.preview-action-param-key` below so the two
     read consistently as "this is describable". */
  .preview-action-type {
    color: var(--c-action); font-weight: 700; font-family: var(--font-numeric); font-size: var(--fs-sm);
    cursor: pointer;
    border-bottom: 1px dotted var(--algo-sky-border-soft, rgba(125,211,252,0.5));
  }
  .preview-action-type:hover,
  .preview-action-type:focus-visible {
    background: rgba(125,211,252,0.12);
  }

  /* Lifespan chip — shows next to row meta when an agent is non-
     persistent. Uses the sky-blue utility palette so it reads as an
     "info tag" rather than a status (which is already colour-coded
     by the dot pill). */
  .agent-lifespan-tag {
    display: inline-block;
    padding: 0 0.3rem;
    border-radius: 2px;
    border: 1px solid var(--btn-sky-border);
    background: var(--btn-sky-bg);
    color: var(--btn-sky);
    font-family: var(--font-numeric);
    font-weight: 700;
    font-size: var(--fs-sm);
    letter-spacing: 0.04em;
  }
  /* New lifespanChip variants — color progresses sky → amber → red as
     the agent's budget is consumed. Grey is the "exhausted / done"
     terminal state. Mirrors lifespanChip()'s `color` field in stores.js. */
  .lifespan-chip {
    display: inline-block;
    padding: 0 0.3rem;
    border-radius: 2px;
    border: 1px solid;
    font-family: var(--font-numeric);
    font-weight: 700;
    font-size: var(--fs-sm);
    letter-spacing: 0.04em;
    cursor: help;
  }
  .lifespan-chip-sky   { color: #7dd3fc; border-color: rgba(125,211,252,0.45); background: rgba(125,211,252,0.10); }
  .lifespan-chip-amber { color: var(--c-action); border-color: rgba(251,191,36,0.55);  background: rgba(251,191,36,0.10); }
  .lifespan-chip-red   { color: var(--c-short); border-color: rgba(248,113,113,0.55); background: rgba(248,113,113,0.12); }
  .lifespan-chip-grey  { color: #94a3b8; border-color: rgba(148,163,184,0.40); background: rgba(148,163,184,0.10); }
  .preview-action-params {
    font-size: var(--fs-xs);
    background: rgba(0,0,0,0.25);
    color: var(--algo-slate-muted);
    padding: 0.25rem 0.35rem;
    border-radius: 2px;
    margin-top: 0.2rem;
    overflow-x: auto;
    max-width: 100%;
    min-width: 0;
    box-sizing: border-box;
    white-space: pre-wrap;
    word-break: break-word;
  }
  /* Click-to-describe (.claude/PLAN.md, Part 2) — subtle dotted
     underline on a top-level JSON key, same visual convention as
     AgentCliEditor's own `.agent-cli-canonical-token` so the two
     click-to-describe surfaces read consistently across the app. */
  .preview-action-param-key {
    cursor: pointer;
    border-bottom: 1px dotted var(--algo-sky-border-soft, rgba(125,211,252,0.5));
  }
  .preview-action-param-key:hover,
  .preview-action-param-key:focus-visible {
    color: var(--algo-sky);
    background: rgba(125,211,252,0.12);
  }
  .preview-action-desc {
    font-size: var(--fs-xs);
    background: rgba(15,23,42,0.5);
    border: 1px solid var(--algo-sky-border-soft, rgba(125,211,252,0.3));
    border-radius: 3px;
    padding: 0.3rem 0.45rem;
    margin-top: 0.3rem;
    display: flex;
    flex-direction: column;
    gap: 0.1rem;
  }
  .preview-action-desc-name {
    font-family: var(--font-mono, monospace);
    font-weight: 600;
    color: var(--algo-sky);
  }
  .preview-action-desc-text { color: var(--algo-muted); }

  /* Tier badge — non-editable mini-pill rendered in each agent's row to
     surface severity at a glance. Same colour family as the edit pills
     but smaller + lowercase to read as a status marker rather than a
     button. Hidden when tier=medium (the default) so default rows stay
     visually quiet. */
  .tier-badge {
    font-size: var(--fs-xs);
    font-family: var(--font-numeric);
    font-weight: 700;
    letter-spacing: 0.05em;
    padding: 0.05rem 0.32rem;
    border-radius: 999px;
    border: 1px solid;
    text-transform: lowercase;
  }
  .tier-badge-critical { background: rgba(248,113,113,0.15); color: var(--c-short); border-color: rgba(248,113,113,0.55); }
  .tier-badge-high     { background: rgba(251,191,36,0.15);  color: var(--c-action); border-color: rgba(251,191,36,0.55); }
  .tier-badge-low      { background: rgba(125,211,252,0.15); color: #7dd3fc; border-color: rgba(125,211,252,0.55); }

  /* Topic badge — secondary identifier shown alongside the tier so the
     operator can see grouped agents at a glance ("these three fires are
     all about holdings_loss"). Lower-key palette than the tier badge. */
  .topic-badge {
    font-size: var(--fs-xs);
    font-family: var(--font-numeric);
    padding: 0.05rem 0.35rem;
    border-radius: 3px;
    background: rgba(126,151,184,0.10);
    color: var(--algo-slate-muted);
    border: 1px solid rgba(255,255,255,0.12);
  }

</style>

<ActivityLogSurface
  context="page"
  defaultTab={logTab}
  label="Log"
  simScope={simActive}
  multiColumn={true}
  hideInlineAccountFilter={false}
  tabs={['order','agent','alerts','system','conn','console','simulator','news']}
  onTabChange={(id) => { logTab = id; }}
  cmdHistory={_cmdHistory}
/>
