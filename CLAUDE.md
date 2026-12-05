# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

---

## Development Commands

**Backend tests** (requires `venv/`):
```bash
venv/bin/pytest backend/tests/ -q --tb=line          # all tests
venv/bin/pytest backend/tests/test_X.py -v           # single file
venv/bin/pytest backend/tests/broker/ -q --tb=line   # broker-layer only
```
Set `PYTEST_RUNNING=1` (conftest does this automatically). Do NOT run with `RAMBOQ_USE_CONN_SERVICE=1` unless the conn service is running.

**Frontend type check** (canonical gate before push):
```bash
cd frontend && npx svelte-check --output machine 2>&1
```

**Frontend dev server** (local only — prod/dev deploy via webhook):
```bash
cd frontend && npm run dev    # vite dev server
cd frontend && npm run build  # production build
```

**E2e tests** (targets dev.ramboq.com or localhost):
```bash
cd frontend && npx playwright test
cd frontend && npx playwright test --ui   # interactive
```

**Complexity gate** (blocks push if D/E/F grade):
```bash
venv/bin/python -m radon cc backend/ -s -n D
```

---

# RamboQuant Project Reference

Sprint diaries + completed-slice history live in [CLAUDE_HISTORY.md](CLAUDE_HISTORY.md).

**Docs layout** — all markdown except CLAUDE.md / CLAUDE_HISTORY.md / README.md lives under `docs/`:

| Path | Contents |
|---|---|
| `docs/specs/` | Feature behavioral contracts — PULSE_SPEC, BROKER_SPEC, NAVSTRIP_SPEC |
| `docs/guides/` | Operator guides — USER_GUIDE, ADMIN_GUIDE, AGENTS_GUIDE, LAB_MCP_GUIDE, SIMULATOR_GUIDE |
| `docs/audits/` | Point-in-time audit snapshots — AUDIT_DEAD_CODE, AUDIT_PERF, AUDIT_UI |
| `docs/DESIGN_GUIDE.md` | Complete architecture + design reference (source for PDF) |
| `docs/MIGRATION.md` | DB migration history |
| `docs/deployment.md` | Server / infra ops runbook |

Spec files are **not** auto-loaded — read them explicitly when working on or testing the relevant surface.

---

## Contents

**Orientation** — [Multi-agent coordination](#multi-agent-coordination-read-first) · 
[Project Overview](#project-overview) · [Deployment](#deployment)

**Cross-cutting** — [Key Patterns](#key-patterns) · [Things to Avoid](#things-to-avoid) · 
[Critical math guards](#critical-math-guards) · [Common Tasks](#common-tasks-where-to-make-changes) ·
[Custom slash commands](#custom-slash-commands)

**Agent-specific docs** — Layer 1: see `~/.claude/agents/broker.md` · 
Layer 2: see `~/.claude/agents/backend.md` · Layer 3: see `~/.claude/agents/frontend.md`

---

## Model Usage

- **Alias**: `claude-sonnet` → currently `claude-sonnet-5` (see global `~/.claude/CLAUDE.md` Model Selection for the canonical definition).
- **Default**: `claude-sonnet` for all agents (frontend, backend, broker, audit). Haiku only per the table below. Opus ONLY when operator explicitly says "use opus".
- Local Qwen proxy (`qwen on|off|status`) routes haiku model IDs to LM Studio when enabled — prefer it for cheap orchestration to save cost.

## Multi-agent coordination (read first)

Specialized subagents in `~/.claude/agents/` dispatched in parallel by default:

| Agent | Layer | Use | Model |
|---|---|---|---|
| `broker` | Layer 1 | `backend/brokers/` — connections, ticker, service, adapters, resilience | claude-sonnet |
| `backend` | Layer 2 | `backend/api/` — routes, models, background, persistence, algo engine | claude-sonnet |
| `frontend` | Layer 3 | `frontend/` — SvelteKit, Svelte 5, ag-Grid | claude-sonnet |
| `backend-test` | Layer 1+2 | pytest + pytest-asyncio — broker + API tests | haiku |
| `playwright` | Layer 3 | Playwright e2e — browser flows, mobile viewport | haiku |
| `audit` | All | Read-only defect review — no writes | claude-opus-5-5 |
| `doc` | All | CLAUDE.md / docs/guides/ / docs/specs/ | haiku |

**Parallel by default** — independent sub-tasks fire together. Sequence only when 
one output feeds another or when audit finds defects.

## Test Coverage Rules (Hard Gates — No Exceptions)

Every code change must be paired with a test that covers the changed lines. This applies to every file in every commit — no waiver for "small" changes, refactors, or one-liners.

**Per-file test location map:**
| Changed file | Required test |
|---|---|
| `backend/brokers/*.py` | `backend/tests/broker/test_*.py` |
| `backend/api/**/*.py` | `backend/tests/test_*.py` |
| `frontend/src/lib/data/*.js` | `frontend/src/lib/__tests__/data/*.test.js` (Vitest) |
| `frontend/src/lib/*.js` or `*.svelte` | `frontend/e2e/*.spec.js` (Playwright) |

**Coverage thresholds (enforced in `/ddev` and `/dprod`):**
- `backend/brokers/` ≥ **80%** — blocks push/merge if below (connections.py + service/app.py need live conn service; structurally unreachable in CI)
- `backend/api/` ≥ **45%** — blocks push/merge if below (auth.py/orders.py/ws.py structurally undertested; 47% actual baseline)
- Vitest (`npx vitest run`) must pass with 0 failures

**Enforcement:** `/impl` self-audit (Step 4) diffs every changed source file and requires a corresponding test change. If missing, a test agent is dispatched before commit. `/ddev` runs `coverage report --fail-under` gates. Neither step can be skipped.

## Bug Fix Workflow (Self-Audit Required)

After implementing any bug fix:
1. Run a self-audit pass — check for structurally unreachable code, overwritten state, SSOT consistency.
2. For any P&L / NavStrip / market-data fix: grep all consumers (derivatives, dashboard, NavStrip, MarketPulse) and verify the fix propagates to every one of them — not just the primary page.
3. Check `git diff --name-only HEAD` — every changed source file must have a corresponding test change in the same commit. If any are missing, dispatch a test agent before committing.
4. Only commit after the self-audit passes.

## Default Workflow

Four-step pipeline for any non-trivial change:

```
plan mode  →  /impl        →  /ddev              →  /dprod (on request)
(agree)       (build on       (sync + merge          (merge dev→main,
               workshop)       workshop→dev,           push prod)
                               test, push dev)
```
Or use **`/depl`** to run all three phases in one command.

**Branch strategy** (as of 2026-08-26):

| Branch | Purpose | Deploy target |
|---|---|---|
| `workshop` | All active implementation work — commits land here first | none (local only) |
| `dev` | Testing / staging — workshop merges here after passing tests | dev.ramboq.com |
| `main` | Production — only merges from dev on explicit operator request | ramboq.com |

**Never commit directly to `dev` or `main`.** ALL commits — implementation and docs — go to `workshop` first.

**Branch sync invariant**: when any phase completes, all three branches must be at the same commit.  
After `/dprod` finishes: `git checkout workshop && git merge main --ff-only && git push origin workshop` — always.

**Plan before implement** — always enter plan mode for non-trivial tasks. During plan mode, write `.claude/PLAN.md` using the format below, then call ExitPlanMode for operator approval. After ExitPlanMode, output exactly: *"Plan ready — run `/impl` to build only, or `/depl` to build + deploy to prod."* Then **STOP**. Do not start implementing. Do not ask for permissions. Do not take any further action. Wait silently for the operator to run `/impl`, `/ddev`, `/dprod`, or `/depl`.

**Operator's role**: requirements, design, defect identification — plan mode only.  
**Claude's role**: research, implementation, test loops, doc updates, deployment — background.

**Implement** (`/impl`): reads `.claude/PLAN.md` → dispatches agents → loops tests to green → commits to `workshop`. Never pushes.  
**Dev deploy** (`/ddev`): sync remote+local dev first (`git fetch origin && git checkout dev && git pull origin dev`), then merge workshop→dev, run pytest + svelte-check, push dev only if all pass.  
**Prod deploy** (`/dprod`): operator explicitly requests → all doc/spec commits go to `workshop` first → merge workshop→dev → merge dev→main → push all three. Final step: `git checkout workshop && git merge main --ff-only && git push origin workshop` so all branches are in sync.  
**Full pipeline** (`/depl`): impl → ddev → dprod in one command, bypass-permissions throughout.

**Sync rule before every workshop→dev merge**: always pull `origin/dev` into local `dev` before merging workshop, to avoid divergence conflicts.

**Sync rule after every dprod**: fast-forward workshop to main (`git checkout workshop && git merge main --ff-only && git push origin workshop`) so all three branches end at the same commit.

### Plan file format (`.claude/PLAN.md`)

Write this file during plan mode before calling ExitPlanMode:

```markdown
# Plan: <short title>

## Task
<what needs to be done — 2-5 sentences>

## Agents
- backend: <task for backend agent, or "skip">
- frontend: <task for frontend agent, or "skip">
- broker: <task for broker agent, or "skip">
- doc: <task for doc agent, or "skip">
- backend-test: <task for test agent, or "skip">
- playwright: <task for playwright agent, or "skip">

## Tests
- pytest: yes/no
- svelte-check: yes/no
- playwright: yes/no

## Commit message
<draft commit message>

## Done when
<human-readable done criteria>
```

Keep agent tasks self-contained — each agent gets its section text as its full brief.

## Scope Discipline

When a change is tied to a specific entity (role, company, page, file, symbol): confirm scope before editing broadly. Do NOT propagate changes to sibling entities unless explicitly asked.

## Long-Running Agents

- Cap background agents at ~30 min wall-clock. If a task hasn't returned by then, surface status and ask before continuing.
- Verify any "broken import" claim by actually running the import before reporting — past runs surfaced false positives.
- When dispatching parallel agents for the same logical task, bundle related files into one agent rather than spawning duplicates that touch the same modules.

---

## Project Overview

**RamboQuant** — production web app at ramboq.com. Portfolio tracking, Gemini AI 
market updates, multi-broker trading.

- **Stack**: Litestar API + SvelteKit frontend
- **Deployment**: Single codebase, prod (`main`) + dev (branches)
- **Database**: PostgreSQL 17 (async SQLAlchemy 2.x); `ramboq` (prod) / `ramboq_dev` (dev)
- **Broker**: Zerodha Kite (primary); Dhan + Groww adapters
- **Auth**: JWT HS256 (24h), PBKDF2-SHA256 passwords

**Current capabilities (2026-06)**:
- Multi-execution ladder (sim → paper → shadow → live, replay)
- Declarative agent grammar (9 built-in)
- Derivatives analytics (multi-leg payoff, σ, EV, R:R)
- Proxy hedges (β regression)
- Multi-broker (Kite / Dhan / Groww), IPv6 binding, basket orders
- MCP server + MCP page (`/admin/mcp`, chat-driven research — renamed from "Lab")

---

## Deployment

| Env | Branch | Path | Port | Domain |
|---|---|---|---|---|
| Prod | `main` | `/opt/ramboq` | 8502 | ramboq.com |
| Dev | other | `/opt/ramboq_dev` | 8503 | dev.ramboq.com |
| Conn service | both | `/opt/ramboq` (shared) | UDS | `/tmp/ramboq_conn.sock` |

Push → webhook → `dispatch.sh` → `deploy.sh` → restart ramboq_api + ramboq_dev_api. 
Conn service restarts only if broker-layer files changed (via `CONN_TOUCHED` flag).

---

## Key Patterns

**Market-data broker resolution** — SSOT: `get_market_data_broker()` in `registry.py`. 
Caches via `contextvars.ContextVar` (`_MDB_CTX`) per-request. Selection order: operator pin > 
`broker_accounts.priority` ASC > insertion. Telemetry: `[MARKET-DATA-BROKER]` / `[MARKET-DATA-FALLBACK]`. 
Background pollers resolve fresh (separate asyncio context). Intentionally NOT wired: `get_sparkline_broker()`, 
`get_historical_brokers()` (budget spread). `@for_all_accounts` untouched (per-account fan-out by design).

**Raw broker-DataFrame cache** — `_RAW_CACHE` (30s TTL). `fetch_holdings/positions/margins` 
memoise returns. One broker round-trip per TTL window shared by routes, nav, investor slice. 
`?fresh=1` + postbacks call `_raw_cache_invalidate(key)`.

**Holiday calendar** — four-tier read: in-process LRU → module-level TTL → PostgreSQL 
`market_holidays` (daily 05:30 IST refresh, retry 30min until 08:00 IST) → NSE API (cold-boot). 
Empty sets cached; buster = date rollover Tiers 1+2, UPSERT Tier 3.

**Market segments** — blocks carry `sessions: list[{start, end}]` + `evening_open_on_holidays`. 
`is_market_open()` signature unchanged; keyword-only overrides when passed. Open/closed checks go
through `_segment_is_open()` (see the "Market open/close determination" entry under Market daily window).

**Multi-account calls**: `@for_all_accounts` returns list[DataFrame]. Callers use `pd.concat(..., ignore_index=True)`.

**Account masking**: `mask_account(s) → str` (digits → #). Used in all alerts + summaries.

**Account-masking campaign — central log filter, producer fixes, numeric Dhan client_id
(2026-10-24; commits `fbb9b785`, `d67266f2`, `f04437cc`)** — Raw broker account codes must never
reach logs or notifications unmasked. Four parts.
- **Central log filter.** `_AccountMaskFilter`
  ([log_store.py:59](backend/shared/helpers/log_store.py#L59)) is attached to the `QueueHandler`
  inside `get_logger()` ([ramboq_logger.py:112](backend/shared/helpers/ramboq_logger.py#L112)), so
  console, file, error-file and `log_events` (and the alert pipeline) all get masked text. It also
  masks `exc_text`.
- **CRITICAL alerts match `ERROR_AGENT`.** `tags_for()`
  ([log_store.py:136](backend/shared/helpers/log_store.py#L136)) stamps `"error"` on CRITICAL
  records. A CRITICAL record carrying `alert_event` is skipped by `_error_agent_self_alerted()`
  ([event_agents.py](backend/api/algo/event_agents.py)), so dedicated CRITICAL agents do not
  double-fire.
- **Producer fixes.** Summary tables in `alert_utils.py` (`_build_funds_rows`,
  `_summary_holdings_rows`, `_summary_positions_rows`, `_partial_outage_warning_lines`) and the MCP
  ping sites in `routes/lab.py` mask before building content. `connections.py` logs Dhan
  token-response status and keys only. (The Bracket/Template/GTT renderers and `template_attach.py`
  catch named here were removed 2026-11; full history: CLAUDE_HISTORY.md.)
  - **Double-mask guard.** `mask_account()` is NOT idempotent. Re-masking `Z1####` yields `Z#####`.
    The `actions_live.py` re-raise sites are left unmasked on purpose, because `chase.py` already
    masked the value upstream. Do not add a second mask at those sites.
- **Numeric Dhan `client_id` (`f04437cc`).** `register_accounts()`
  ([utils.py:243](backend/shared/helpers/utils.py#L243)) takes `client_ids` and ALIASES each to its
  account's computed mask (not a new mask from the digits, which would collide). Threaded through
  `connections.py`, `brokers/service/schemas.py` and `brokers/service/routes.py`.
  `_pb_redact_payload_for_log()` in `orders.py` masks the value instead of dropping the key.
  Deploy coupling: takes effect only after a PROD deploy that sets `CONN_TOUCHED`.
- Invariant: a raw broker account identifier, alphanumeric or numeric, never reaches a log file,
  `log_events`, Telegram, ntfy or email unmasked. Tests: `test_log_store.py` (filter and
  `tags_for`), `test_dhan_numeric_account_mask_2026_10_24.py`.
  Full incident history: CLAUDE_HISTORY.md.

**Singleton Connections** — thread-safe startup init. On `RAMBOQ_USE_CONN_SERVICE=1` populates 
registry with RemoteBroker stubs.

**RemoteBroker.translate_qty** — `RemoteBroker` (active when `RAMBOQ_USE_CONN_SERVICE=1`)
inherits a no-op `translate_qty` from the base class; it MUST override to forward to the
conn service so MCX/NCO contracts→lots translation happens correctly. Fixed 2026-07-15:
`backend/brokers/client/remote_broker.py` delegates via `self._call("translate_qty", ...)`.
Any new broker proxy layer must do the same — failing to do so sends raw contract qty
(e.g. 100 contracts) as 100 lots to the Kite adapter, hitting the 50-lot ceiling.

**Kite REST login hammered `kite.zerodha.com/api/login` for 6+ hours with no cooloff — no cross-call memory after a login failure (2026-11-20; commit `78ee0b1e`)** —
A rejected Kite login was retried on every broker-data request, which kept a provider-side IP block
alive. `KiteConnection` now mirrors `DhanConnection`'s cross-call cooloff.
- **Cooloff state.** `_KITE_LOGIN_COOLOFF_PATH` ([connections.py:80](backend/brokers/connections.py#L80)),
  `_login_blocked_until`/`_login_fail_streak` on `KiteConnection.__init__`
  ([connections.py:480-481](backend/brokers/connections.py#L480)), persisted to disk and restored on
  boot ([connections.py:515-516](backend/brokers/connections.py#L515)). The gate in `get_kite_conn()`
  is at [connections.py:616](backend/brokers/connections.py#L616). `_attempt_login_with_cooloff()`
  ([connections.py:659](backend/brokers/connections.py#L659)) is the sole place the cooloff is set or cleared.
- **Escalation** 120 s → 240 s → 480 s → 960 s, capped at 1800 s.
- **Short-circuit.** While cooling, `get_kite_conn()` raises with no outbound HTTP call. A still-valid
  cached token is never blocked (the gate sits after `_validate_or_clear_kite_token()`).
- **Chokepoint.** `_kite_or_none()` (`backend/shared/helpers/decorators.py`, used by `@for_all_accounts`)
  calls `get_kite_conn(test_conn=True)` on every fetch, so gating that one call is sufficient.
- Tests: `backend/tests/broker/test_kite_login_cooloff.py` (14 tests) +
  `backend/tests/broker/conftest.py` (autouse fixture isolating the Kite and Dhan cooloff disk paths).
  Pointers: [connections.py:69](backend/brokers/connections.py#L69), [connections.py:656](backend/brokers/connections.py#L656), [connections.py:434](backend/brokers/connections.py#L434), [connections.py:80](backend/brokers/connections.py#L80), [connections.py:480-481](backend/brokers/connections.py#L480), [connections.py:515-516](backend/brokers/connections.py#L515), [connections.py:616](backend/brokers/connections.py#L616), [connections.py:659](backend/brokers/connections.py#L659), [decorators.py](backend/shared/helpers/decorators.py).
- Open, not covered here: ZJ6294's KiteTicker WebSocket rejects reconnects with `403` after the 08:00 IST restart.
  Full incident history: CLAUDE_HISTORY.md.
- Invariant: a connection layer must never retry a non-transient auth failure unconditionally on every
  call. A login failure needs the same cross-call cooldown memory `DhanConnection` already has,
  escalating on repeated failures. The system must not itself become the reason a provider-side
  anomaly or rate-limit block persists.

**Per-account failures degrade one account, never the batch (2026-11-20; six broker-resilience fixes)** —
A single account's failure must degrade only that account, never vanish silently or abort the batch.
- **Ticker failover advances past a dead candidate.** `_first_live_failover_candidate()`
  ([app.py:202](backend/brokers/service/app.py#L202)) walks the full list, skipping accounts where
  `_is_login_cooling_off()` ([app.py:176](backend/brokers/service/app.py#L176)) is true; it reads
  `KiteConnection.is_login_cooling_off()` ([connections.py:736](backend/brokers/connections.py#L736)).
  Failover is attempted from `_attempt_failover_swap()` ([app.py:434](backend/brokers/service/app.py#L434)).
  Sort key is `(priority, account_code)` ([app.py:144-147](backend/brokers/service/app.py#L144)).
- **The per-account signal survives the conn_service boundary.** `InternalAccountEnvelope`
  ([schemas.py:76](backend/brokers/service/schemas.py#L76)) carries `account`, `stale`, `stale_since`
  and `fetch_failed`. `_df_list_to_per_account()` ([routes.py:178](backend/brokers/service/routes.py#L178))
  emits one envelope per account, including zero-row failed accounts. `_fetch_per_account()`
  ([sync.py:51](backend/brokers/client/sync.py#L51)) rebuilds the same `.attrs` keys that
  `_stale_substitute_frame()` sets in-process ([sync.py:88-105](backend/brokers/client/sync.py#L88)).
  The async sibling `backend/brokers/client/api.py` was left untouched.
- **conn_service preloads the DB LKG tier on boot.** `_preload_db_lkg_on_startup()`
  ([app.py:1162](backend/brokers/service/app.py#L1162)) calls the same `_preload_db_lkg_cache()`
  ([background.py:2521](backend/api/background.py#L2521)), registered in `create_app()`'s startup hooks
  ([app.py:110](backend/brokers/service/app.py#L110)).
- **Holdings freezes to LKG on a plain exception.** `_fetch_holdings_local()`'s except block
  ([broker_apis.py:1706-1715](backend/brokers/broker_apis.py#L1706)) calls `_lkg_or_fallback("holdings", ...)`.
- **Construction or enrichment errors degrade one account.** `_per_account()` in
  `for_all_accounts` ([decorators.py:202](backend/shared/helpers/decorators.py#L202)) wraps `get_broker(acc)`
  in its own try ([decorators.py:208-234](backend/shared/helpers/decorators.py#L208)) and returns a
  `fetch_failed` sentinel. `_enrich_holdings` and `_enrich_positions` degrade to `_lkg_or_fallback`
  ([broker_apis.py:1731-1743](backend/brokers/broker_apis.py#L1731),
  [:2437-2450](backend/brokers/broker_apis.py#L2437)).
- **Disabling the last active account no longer raises `IntegrityError`.** `_seed_db_from_yaml()`
  ([connections.py:2368](backend/brokers/connections.py#L2368)), re-run from `_load_active_broker_rows()`
  ([connections.py:2028](backend/brokers/connections.py#L2028)), inserts only genuinely new codes
  ([connections.py:2397-2403](backend/brokers/connections.py#L2397)).
- **Enable/disable lives in the navbar health popup.** `BrokerHealthBadge.svelte` toggles
  `is_active` ([BrokerHealthBadge.svelte:230-238](frontend/src/lib/BrokerHealthBadge.svelte#L230)),
  scoped via `openActivityModal(tab, account)` ([stores.js:1022](frontend/src/lib/stores.js#L1022));
  `BrokerAccountHealth.is_active` is at [health.py:779](backend/api/routes/health.py#L779).
  - **Never infer enabled state from `state`.** `state` reflects fetch history only; a disabled account
    can show any colour. `is_active` must be read directly
    ([BrokerHealthBadge.svelte:89-104](frontend/src/lib/BrokerHealthBadge.svelte#L89)).
- *Complexity helpers.* `_breaker_guard_frame()` ([broker_apis.py:1597](backend/brokers/broker_apis.py#L1597)),
  `_interval_gate_frame()` ([:1615](backend/brokers/broker_apis.py#L1615)) and `_lkg_or_fallback()`
  ([:1644](backend/brokers/broker_apis.py#L1644)) keep the holdings/positions fetchers under the CC gate.
- Tests: `broker/test_watchdog_states.py`; `broker/test_conn_client_degraded_response.py`;
  `broker/test_conn_service_lkg_preload_startup.py`; `broker/test_holdings_r1_substitution.py`;
  `broker/test_token_renewal.py::TestDecoratorGetBrokerResolutionFailureIsolation`;
  `broker/test_positions_r1_substitution.py::TestEnrichmentFailureFreezesToLKG`;
  `broker/test_seed_db_from_yaml.py`.
- Open, not fixed (deferred): a sole healthy Kite account whose WebSocket exhausts its reconnect budget
  is not recovered intraday; the `?fresh=1` and `skip_ltp` paths bypass the closed-hours fallback;
  `holdings.py:_is_full_outage`, `order_release.py:_positions_data_unreliable` and
  `nav.py:_substitute_degraded_frames` still read only top-level `.attrs`. Full incident history: CLAUDE_HISTORY.md.
  Pointers: [app.py:434](backend/brokers/service/app.py#L434), [app.py:202](backend/brokers/service/app.py#L202), [app.py:176](backend/brokers/service/app.py#L176), [connections.py:736](backend/brokers/connections.py#L736), [app.py:144-147](backend/brokers/service/app.py#L144), [schemas.py:76](backend/brokers/service/schemas.py#L76), [routes.py:178](backend/brokers/service/routes.py#L178), [sync.py:51](backend/brokers/client/sync.py#L51), [sync.py:88-105](backend/brokers/client/sync.py#L88), [app.py:1162](backend/brokers/service/app.py#L1162), [app.py:110](backend/brokers/service/app.py#L110), [background.py:2521](backend/api/background.py#L2521), [broker_apis.py:1706-1715](backend/brokers/broker_apis.py#L1706), [decorators.py:202](backend/shared/helpers/decorators.py#L202), [decorators.py:208-234](backend/shared/helpers/decorators.py#L208), [broker_apis.py:1731-1743](backend/brokers/broker_apis.py#L1731), [broker_apis.py:2437-2450](backend/brokers/broker_apis.py#L2437), [connections.py:2028](backend/brokers/connections.py#L2028), [connections.py:2368](backend/brokers/connections.py#L2368), [connections.py:2397-2403](backend/brokers/connections.py#L2397), [BrokerHealthBadge.svelte:230-238](frontend/src/lib/BrokerHealthBadge.svelte#L230), [stores.js:1022](frontend/src/lib/stores.js#L1022), [health.py:779](backend/api/routes/health.py#L779), [BrokerHealthBadge.svelte:89-104](frontend/src/lib/BrokerHealthBadge.svelte#L89), [broker_apis.py:1597](backend/brokers/broker_apis.py#L1597), [broker_apis.py:1615](backend/brokers/broker_apis.py#L1615), [broker_apis.py:1644](backend/brokers/broker_apis.py#L1644). Tests: `broker/test_watchdog_states.py`, `broker/test_conn_client_degraded_response.py`, `broker/test_conn_service_lkg_preload_startup.py`, `broker/test_holdings_r1_substitution.py`, `broker/test_token_renewal.py::TestDecoratorGetBrokerResolutionFailureIsolation`, `broker/test_positions_r1_substitution.py::TestEnrichmentFailureFreezesToLKG`, `broker/test_seed_db_from_yaml.py`, `test_account_stale_semantics.py`.
- Invariant: a per-account failure (login, fetch, enrichment or construction) degrades only that
  account. It must never vanish silently or crash the batch. The conn_service wire must carry the same
  failure signal an in-process call would.

**A blocked Kite login must show red, say why, escalate once and recover on re-enable (2026-11-20)** —
A cooling-off Kite login must never look healthy, its real error must reach the operator, and it escalates once per episode.
- **Health chip stays red.** `_health_heartbeat()` ([app.py:364](backend/brokers/service/app.py#L364)) skips the success stamp while `is_login_cooling_off() is True` ([app.py:410-431](backend/brokers/service/app.py#L410)). The health payload carries `is_cooling_off`/`blocked_until` via `merge_kite_cooloff_state()` ([broker_apis.py:1280](backend/brokers/broker_apis.py#L1280)). `_hlth_resolve_state()` ([health.py:866](backend/api/routes/health.py#L866)) returns `red` on `is_cooling_off`.
- **Failed login does not advance the connection timestamp.** `_mark_conn_fresh()` ([connections.py:673](backend/brokers/connections.py#L673)) runs only on confirmed success ([connections.py:746](backend/brokers/connections.py#L746), [connections.py:760](backend/brokers/connections.py#L760)).
- **Zerodha's real error text is captured.** `_extract_http_error_message()` ([connections.py:342](backend/brokers/connections.py#L342)) feeds the `[KITE-LOGIN-COOLOFF]` line and the blocked-alert record; the `retry_kite_conn` exhaustion line includes the last exception text ([decorators.py:89-93](backend/shared/helpers/decorators.py#L89)).
- **One escalation alert per blocked episode.** At the 1800s cap ([connections.py:846](backend/brokers/connections.py#L846)), `_attempt_login_with_cooloff()` logs one ERROR via `_DISPATCH_LOGGER` with `alert_event="broker_login_blocked"`, `self_alerted=True`, `action_required=True`. One-shot flag `_blocked_alert_sent` ([connections.py:539](backend/brokers/connections.py#L539)), cleared on next successful login ([connections.py:891](backend/brokers/connections.py#L891)).
  - Seeded `BROKER_LOGIN_BLOCKED_AGENT` (slug `broker-login-blocked-alert`, critical tier, [event_agents.py:2856](backend/api/algo/event_agents.py#L2856)) renders via `_render_broker_login_blocked` ([event_agents.py:729](backend/api/algo/event_agents.py#L729)), not `generic_notice`. `SEED_VERSION` is now 14 ([event_agents.py:2959](backend/api/algo/event_agents.py#L2959)).
  - Channels from `_PER_SLUG_OVERRIDES` ([alert_routing.py:55](backend/api/algo/alert_routing.py#L55)): Telegram, ntfy urgent, email, all `gate: False`. Deactivating the agent silences this alert (accepted tradeoff, as `app_message.py`).
- **Retries stop for a known cooloff.** `KiteLoginCoolingOff` ([errors.py:47](backend/brokers/errors.py#L47)) is raised by the gate in `get_kite_conn()` ([connections.py:755](backend/brokers/connections.py#L755)); `retry_kite_conn` makes one attempt and logs DEBUG ([decorators.py:52-69](backend/shared/helpers/decorators.py#L52)). Other exceptions keep 3 attempts and an ERROR.
- **Backoff.** `exponential_backoff_seconds()` ([backoff.py:30](backend/shared/helpers/backoff.py#L30)) computes `min(base * 2**attempt, cap)`. Login cooloff uses `base=120.0, cap=1800.0` ([connections.py:797](backend/brokers/connections.py#L797)); `retry_kite_conn` uses `base=1.0, cap=30.0` ([decorators.py:108](backend/shared/helpers/decorators.py#L108)). The base is 1.0, not 2.0 (table-driven parity in [test_backoff.py](backend/tests/broker/test_backoff.py)).
- **Registry skips a cooling-off Kite broker.** `PriceBroker._try()` ([registry.py:418-422](backend/brokers/registry.py#L418)) checks `_conn.is_login_cooling_off() is True`. Inert under conn_service cutover (`RemoteBroker` stubs have no `_conn`).
- **Funds LKG preload.** `_preload_db_lkg_cache()` ([background.py:2602](backend/api/background.py#L2602)) loads `kind='funds'` rows filtered to `exchange='EQUITY'` ([background.py:2698](backend/api/background.py#L2698)). Inert today: `daily_snapshot.py` writes both segments under `symbol='__seg__'`, so the writer collapses them. Fix the writer, do not loosen the filter.
- **Audit log decodes gzip.** `_audit_make_send_wrapper()` captures `content-encoding` ([audit.py:277](backend/api/audit.py#L277)); `_audit_decode_body()` ([audit.py:291](backend/api/audit.py#L291)) gunzips before parsing.
- **NAV flags a disabled account as understated.** `_resolve_conn_keys()` ([nav.py:547](backend/api/algo/nav.py#L547)) cross-references the `broker_accounts` table; `_resolve_inactive_db_accounts()` ([nav.py:600](backend/api/algo/nav.py#L600)) keys on `BrokerAccount.is_active.is_(False)`.
- **Re-enable forces a books refresh.** `update_account()` ([brokers.py:549](backend/api/routes/brokers.py#L549)) detects False-to-True ([brokers.py:568](backend/api/routes/brokers.py#L568)) and spawns `_force_refresh_one_account_after_reenable()` ([brokers.py:270](backend/api/routes/brokers.py#L270)). It refreshes all accounts, bypassing the closed-hours gate; one-shot, not polling.
- **Confirm modal.** `BrokerHealthBadge.svelte` ([:383](frontend/src/lib/BrokerHealthBadge.svelte#L383)) uses `ConfirmModal` pinned to `--z-confirm-over-drawer` = 20050 ([app.css](frontend/src/app.css#L321)).
- **Stale health poll note.** `_pollBrokerHealth()` ([stores.js:1463](frontend/src/lib/stores.js#L1463)) keeps last-good accounts and sets `pollStale`; footer `.bh-footer-stale` ([BrokerHealthBadge.svelte:366-371](frontend/src/lib/BrokerHealthBadge.svelte#L366)).
- **"Invalid `api_key` or `access_token`" is an auth failure.** Classifier list in [auth_error.py:22](backend/shared/helpers/auth_error.py#L22); recorded as `auth_fail`.
- Deploy coupling: `connections.py`, `registry.py`, `errors.py`, `broker_apis.py` and conn_service files take effect only after a PROD deploy that sets `CONN_TOUCHED`. Open: no located Playwright spec for the `ConfirmModal` swap or stale-poll footer.
- Tests: `broker/test_backoff.py`; `broker/test_kite_login_cooloff.py`; `broker/test_kite_login_error_message.py`; `broker/test_broker_login_cooloff_surface.py`; `broker/test_funds_lkg_preload.py`; `test_broker_login_blocked_alert.py`; `test_health_login_cooloff_override.py`; `test_audit_gzip_encoding_fix.py`; `test_nav_resolve_conn_keys_db_crossref.py`; `test_broker_update_account_force_refresh.py`.
  Pointers: [app.py:364](backend/brokers/service/app.py#L364), [app.py:410-431](backend/brokers/service/app.py#L410), [broker_apis.py:1280](backend/brokers/broker_apis.py#L1280), [broker_apis.py:1332](backend/brokers/broker_apis.py#L1332), [health.py:866](backend/api/routes/health.py#L866), [connections.py:673](backend/brokers/connections.py#L673), [connections.py:746](backend/brokers/connections.py#L746), [connections.py:760](backend/brokers/connections.py#L760), [connections.py:342](backend/brokers/connections.py#L342), [decorators.py:89-93](backend/shared/helpers/decorators.py#L89), [connections.py:846](backend/brokers/connections.py#L846), [connections.py:539](backend/brokers/connections.py#L539), [connections.py:891](backend/brokers/connections.py#L891), [event_agents.py:2856](backend/api/algo/event_agents.py#L2856), [event_agents.py:729](backend/api/algo/event_agents.py#L729), [event_agents.py:2959](backend/api/algo/event_agents.py#L2959), [alert_routing.py:55](backend/api/algo/alert_routing.py#L55), [errors.py:47](backend/brokers/errors.py#L47), [connections.py:755](backend/brokers/connections.py#L755), [decorators.py:52-69](backend/shared/helpers/decorators.py#L52), [backoff.py:30](backend/shared/helpers/backoff.py#L30), [connections.py:797](backend/brokers/connections.py#L797), [decorators.py:108](backend/shared/helpers/decorators.py#L108), [registry.py:418-422](backend/brokers/registry.py#L418), [background.py:2602](backend/api/background.py#L2602), [background.py:2698](backend/api/background.py#L2698), [audit.py:277](backend/api/audit.py#L277), [audit.py:291](backend/api/audit.py#L291), [nav.py:547](backend/api/algo/nav.py#L547), [nav.py:600](backend/api/algo/nav.py#L600), [brokers.py:549](backend/api/routes/brokers.py#L549), [brokers.py:568](backend/api/routes/brokers.py#L568), [brokers.py:270](backend/api/routes/brokers.py#L270), [BrokerHealthBadge.svelte:383](frontend/src/lib/BrokerHealthBadge.svelte#L383), [app.css:321](frontend/src/app.css#L321), [stores.js:1463](frontend/src/lib/stores.js#L1463), [BrokerHealthBadge.svelte:366-371](frontend/src/lib/BrokerHealthBadge.svelte#L366), [auth_error.py:22](backend/shared/helpers/auth_error.py#L22). Tests also: `test_health_login_cooloff_override.py`, `broker/test_kite_login_error_message.py`.
- Invariant: a blocked login is never shown as healthy, and its real cause reaches the operator. It
  escalates once per episode through a dedicated, routed alert. Retries never hammer a known cooloff.
  A re-enabled account is refreshed on the spot. A funds or margins gap is always reported, never
  silently passed as current.
  Full incident history: CLAUDE_HISTORY.md.

**`secrets.yaml` edits to an existing broker account are a silent no-op — the database is the live source of truth for credentials (2026-11-20)** —
For an account that already has a `broker_accounts` row, `secrets.yaml` is read only for first-time seeding; edits there do nothing.
- Live credentials are decrypted from the row: `_build_kite_conn()` ([connections.py:2428](backend/brokers/connections.py#L2428)) via `_load_active_broker_rows()` ([connections.py:2225](backend/brokers/connections.py#L2225)). `_seed_db_from_yaml()` ([connections.py:2565](backend/brokers/connections.py#L2565)) inserts only codes absent from the table.
- Rotate existing-account credentials with `PATCH /api/admin/brokers/{account}` ([brokers.py](backend/api/routes/brokers.py)) or the `/admin/brokers` UI. Secrets that cannot live in the DB (`db_user`/`db_password`, `admin_password`, `cookie_secret`, third-party/SMTP/Telegram/ntfy keys, MCP and postback tokens) stay in `secrets.yaml`.
- Drift check: `run_credential_drift_check()` ([`credential_drift_check.py`](backend/brokers/credential_drift_check.py)) runs at `conn_service` startup via `_check_credential_drift_on_startup()` ([`service/app.py`](backend/brokers/service/app.py)). It logs a WARNING `[CREDENTIAL-DRIFT]` per account per field on a YAML/DB mismatch, never the raw secret, and never raises or auto-corrects. Low-entropy secrets (Dhan trading PIN, `totp_token`) are excluded. Tests: `backend/tests/broker/test_credential_drift_check.py` (14 cases).
  Pointers: [connections.py:2105](backend/brokers/connections.py#L2105), [connections.py:2225](backend/brokers/connections.py#L2225), [connections.py:2428](backend/brokers/connections.py#L2428), [connections.py:2565](backend/brokers/connections.py#L2565), [`service/app.py`](backend/brokers/service/app.py), [brokers.py](backend/api/routes/brokers.py), [`credential_drift_check.py`](backend/brokers/credential_drift_check.py).
- Invariant: for an existing broker account, the `broker_accounts` row is authoritative for credentials.
  A `secrets.yaml` change to that account is not applied and must never be assumed to be. The
  seed step only ever inserts codes absent from the table.
  Full incident history: CLAUDE_HISTORY.md.

**Re-enabling a connection during closed hours also refreshes the frozen snapshot, not just the live cache (2026-11-20)** —
The closed-hours routes read only `daily_book`, so a re-enable's live refresh was invisible while the market stayed closed.
- `snapshot_daily_book()` ([`daily_snapshot.py:1389`](backend/api/algo/daily_snapshot.py#L1389)) takes `accounts: Optional[list[str]] = None`. `_force_refresh_one_account_after_reenable()` ([`brokers.py`](backend/api/routes/brokers.py)) then calls `_last_completed_trading_session_date()` (floor-walk, never a weekend/holiday date), `_daily_book_row_exists()` (skip-write guard) and `_snapshot_books_if_closed()`, which gates on `snapshot_gate._any_segment_open()`, the same function the route gate uses. It writes with `market_open=False` and no `settled` kwarg.
- `_fetch_account_data` calls raw `broker.holdings()`/`broker.positions()`, never the LKG wrappers, so a failure returns `[]` and cannot launder stale data under a fresh timestamp. The refresh task is held in a module-level set so GC cannot drop it.
- Open, not fixed: the holdings closed-hours gate checks NSE only, so an account re-enabled in the 15:30–23:30 weekday window (MCX open) may still show stale holdings.
- Lives in the main API process; a normal API-only deploy picks it up (no `CONN_TOUCHED`).
- Tests: `test_broker_update_account_force_refresh.py` (`TestLastCompletedTradingSessionDate`, `TestDailyBookRowExists`, `TestSnapshotBooksIfClosed`), `test_daily_snapshot.py` (`TestSnapshotDailyBookAccountsScoping`).
  Pointers: [`daily_snapshot.py:1389`](backend/api/algo/daily_snapshot.py#L1389), [`brokers.py`](backend/api/routes/brokers.py), `background.py:_task_closed_hours_refresh`, `background.py:_pcf_eod_already_fired_today`, `snapshot_gate._any_segment_open()`.
- Invariant: re-enabling a connection during closed hours produces one new `daily_book` row for that
  one account, dated the last real completed trading session — never a weekend/holiday date, never
  touching any other account's snapshot, and never written twice for the same session.
  Full incident history: CLAUDE_HISTORY.md.

**Execution mode resets to LIVE on admin/designated prod login (2026-11-02; commit `c7e66df7`)** —
A prior session's Paper or Shadow toggle does not carry into a new privileged prod login. On `login` for role `admin` or `designated` ([`auth.py:855`](backend/api/routes/auth.py#L855)), the handler calls `reset_to_live_mode(reason=f"login by {username}")` ([`execution.py:228`](backend/api/routes/execution.py#L228)). Prod-only (`_DEV_MODES`, [`execution.py:47`](backend/api/routes/execution.py#L47)); same code as the navbar `live` branch ([`execution.py:174`](backend/api/routes/execution.py#L174)).
- Driver stop runs BEFORE the settings writes, because a sim driver's `stop()` calls `_revert_settings()` ([`sim/driver.py`](backend/api/algo/sim/driver.py)) and could undo the reset.
- Best-effort: a failure logs a warning and never blocks login. Side effect: it also stops another operator's sim or replay run (cancel source `sim_stop`).
- Invariant: a privileged prod login always lands in LIVE, and the login itself never fails on this reset.
  Full incident history: CLAUDE_HISTORY.md.

**Closed-hours route gate** — `closed_hours_or_broker()` in `snapshot_gate.py` CANONICAL gate. 
Invariant: `broker_fn` NEVER called when closed. Returns source tags: `'live'` / `'snapshot'` / 
`'snapshot-fallback'`. Every new data route MUST use. Tests patch `_any_segment_open()`.

**Firm NAV (`/api/auth/firm-nav`, PUBLIC unauthenticated) has the closed-hours gate on every leg (2026-10-30)** —
The public route was triggering a live broker round-trip about every 30s, around the clock, including closed weekends.
- `_fetch_positions_phase` gates on `_any_segment_open()` and falls back to `_fetch_positions_from_snapshot()` (reuses `positions.py:_positions_snapshot()`). `_compute_firm_nav()`'s direct fetch runs only on the branch that consumes it; the closed-branch last-resort broker fallback is lazy (`_auth_nav_legacy_broker_fallback()`).
- Positions use `_any_segment_open()` (NSE+MCX); holdings keep the NSE-only check (equity-only).
- Invariant: no leg of the public firm-NAV call chain may call the live broker while every segment is closed and a real snapshot
  exists; a broker call there is reached only as a genuine last resort, never as the default path.
- Tests: `test_nav_degraded_fetch_freeze.py::TestPositionsPhaseMarketHoursGate`, `test_auth_nav_off_hours_baseline_diff.py`.
  Full incident history: CLAUDE_HISTORY.md.

**Staleness indicator freeze rule — any degraded/failed fetch must freeze to last-known-good** (2026-09) — A degraded or failed broker fetch shows the last-known-good value with explicit staleness marking, never a silent 0/blank.
- Backend: `sync.py:_failed_sentinel()` (lines 42–48) and the `payload.errors` check (lines 77–82) in `backend/brokers/client/sync.py:_fetch_per_account`; `backend/api/routes/positions.py:_is_positions_outage()` (lines 625–651); `_accounts_flagged_stale()` (lines 654–677) feeding `PositionsResponse.stale_accounts`.
- Frontend: `dataStore.svelte.js` (line 135) `meta` extractor; stale rows use `row-account-stale` (app.css:819–831) and the `STALE@HH:MM` badge (pulseColumns.js:417).
- Invariant: any response carrying `stale_accounts` or `source='snapshot-fallback'` is never written to Tier 2 (localStorage) to prevent next page load from poisoning the cache with a masked-failure value. See memory `feedback_market_close_snapshot`.

**Cross-account aggregates must not freeze on single-account degradation (2026-09-29)** — Frontend totals use include-not-exclude aggregation: they sum every non-TOTAL row actually present, including stale accounts' substituted LKG values, and never freeze to a remembered scalar.
- `fundsAggregate.js` (`sumMarginAvail`, `sumMarginTotal`, `sumLiveCashTotal`) returns `null` only when `fundRows` is null/empty; `PositionStrip.svelte` `fmtMoney()` renders `null → '—'`.
- Invariant: a per-account stale flag never blocks the cross-account aggregate or causes a false 0.

**Reactive safety (state_unsafe_mutation prevention)** — Never call `get(store)` directly inside `$derived(...)`. Always wrap in `untrack()` or use `safeRead(store)` from `frontend/src/lib/utils/safeRead.js`. For symbol data, use `liveSnap(sym)` from `symbolStore.svelte.js`. The `state_referenced_locally` compiler warning surfaces these at build time — do NOT suppress it globally; add per-line `svelte-ignore state_referenced_locally` with a one-line justification comment at each suppression site.

**Module-level fetch caches must never cache a failure as a truthy empty result (2026-09-30, commit 85ca09f5)** — A "fetch once, cache forever" module variable must not memoize a failed fetch's `[]` as a valid answer.
- Fix pattern: on a thrown exception leave the cache at `null` so the next caller retries; only a real response (including a genuinely empty one) is cached (`frontend/src/lib/data/templates.js:loadOrderTemplates()`).
- Diagnosis hint: "works in fresh automated runs, fails in a persistent browser tab even after clearing cache" points at in-memory module state surviving soft navigation.
- Invariant: a module-level "fetch once, cache forever" pattern must distinguish "fetch failed" from "fetch succeeded with nothing" — only the latter is a valid, cacheable answer.
  Full incident history: CLAUDE_HISTORY.md.

**Broker auth health badge** — `BrokerHealthBadge.svelte` (admin/designated navbar, polls 30s 
via `visibleInterval`). State: green (last_good < 5min), amber (stale), red (last_fail > last_ok). 
Worst state drives color. Click opens per-account modal.

**Ticker idle badge on non-trading days — status-only refresh (2026-10-24; commits `0410c7e3`, `a252883c`)** — The idle badge must show a confirmed closed day as idle at any hour, without ever connecting.
- `_ticker_calendar_refresh_idle_status(today)` ([background.py:3980](backend/api/background.py#L3980)) takes no `do_connect` parameter and runs from the ticker-watchdog loop. `_snapshot_stop_ticker()` ([background.py:3315](backend/api/background.py#L3315)) clears the connected flag in a `finally` ([:3363](backend/api/background.py#L3363)) at the 23:31 stop.
- `brokerAccountDisplayState(state, tickerIdle)` ([brokerHealthState.js:116](frontend/src/lib/data/brokerHealthState.js#L116)) keeps red > idle > amber > green.
- Invariant: a closed-day idle state comes from the calendar at any hour. A connected or failed
  account is never displayed as idle.
- Invariant: a stopped ticker is never reported as connected.
  Tests: `backend/tests/test_ticker_calendar_gate.py`, `frontend/src/lib/__tests__/data/brokerHealthState.test.js`.
  Pointers: [background.py:3764](backend/api/background.py#L3764) (`_TICKER_CALENDAR_STATE`), [background.py:3980](backend/api/background.py#L3980), [background.py:3315](backend/api/background.py#L3315), [background.py:3363](backend/api/background.py#L3363), [brokerHealthState.js:116](frontend/src/lib/data/brokerHealthState.js#L116).
  Full incident history: CLAUDE_HISTORY.md.

**Snapshot freshness checker — `check_stale_snapshots.py` config and DSN (2026-10-24; commit `b753b0c8`)** —
The [scripts/check_stale_snapshots.py](scripts/check_stale_snapshots.py) freshness check uses `yaml.safe_load()` and URL-quotes `user`/`password` in `_build_dsn()`; the `_SURFACES` nav query uses `NavDaily.as_of_date`.
- Invariant: a freshness check must never classify a config-parse or DSN-construction defect as the
  expected "DB unreachable" exit.
  Tests: `backend/tests/test_check_stale_snapshots_yaml.py`. Full incident history: CLAUDE_HISTORY.md.

**Agent action-dispatch SSOT (2026-10-08; `help` added 2026-10-23)** —
`_LIVE_ACTION_HANDLERS`/`_NOOP_ACTION_HANDLERS` in `backend/api/algo/actions.py` are the sole action-dispatch tables.
Real broker actions go through `_dispatch_live_action()` to `_action_live_*` in `actions_live.py`; non-broker noops
(`monitor_order`/`deactivate_agent`/`set_flag`/`log`/`help`/`send_summary`/`send_market_status`) go through `_al_run_noop_handler()`.
Dispatch-table resolver names need not match the DSL token (`log` → `emit_log`, `help` → `help_lookup`).
`GrammarRegistry`'s `actions` table (`grammar_registry.py`) is catalog metadata only and is never live-dispatched.
The 7 dead grammar-resolver stubs were removed; their `agent_grammar.yaml` `resolver:` lines are explicit `null` (not deleted), so `seed_grammar_tokens()` overwrites stale DB resolver strings.
Full history: CLAUDE_HISTORY.md.

**`log` token (renamed from `emit_log`), `priority` param, `help` action, structural DEBUG exemption (2026-10-23)** —
- `log(level=..., priority=..., message=...)` is the DSL token; `priority` is threaded into the log `extra` only when set, and `_rec_tracked_ntfy_priority()` ([event_agents.py](backend/api/algo/event_agents.py)) honours an explicit `rec["extra"]["priority"]` first. `debug(x)` never sets priority.
- `help` action (resolver `help_lookup`) is read-only catalog introspection via `GrammarRegistry.find_tokens(name)`; it is logged at DEBUG with no alert tags.
- Structural DEBUG exemption: `event_agents.py:_dispatch_agent`'s loop drops any `level == "DEBUG"` record before conditions are evaluated, for every `kind='event'` agent. Test: `backend/tests/test_help_lookup_action.py::TestDebugExemption`.
- Golden baseline `backend/tests/golden/agent_grammar_baseline.json` is kept in lockstep with the YAML (`test_system_tokens_byte_for_byte_equal_to_baseline`).
- Open follow-up: stale fixtures still name `emit_log` in `frontend/src/lib/__tests__/consoleDispatch.test.js` and `agentsDecompiler.test.js`, plus comments in `LogPanel.svelte` (~L355) and `backend/api/algo/events.py` (~L188).
  Pointers: [actions.py](backend/api/algo/actions.py), [grammar_registry.py](backend/api/algo/grammar_registry.py), [event_agents.py:_dispatch_agent](backend/api/algo/event_agents.py), [agents.js](frontend/src/lib/command/grammars/agents.js). Tests: `backend/tests/test_help_lookup_action.py::TestDebugExemption`, `backend/tests/golden/agent_grammar_baseline.json` (`test_system_tokens_byte_for_byte_equal_to_baseline`).
  Full history: CLAUDE_HISTORY.md.

**Unified agent DSL — one statement vocabulary, `WHEN…DO…` is the only conditional wrapper (2026-10-23)** —
The Console grammar ([agents.js](frontend/src/lib/command/grammars/agents.js)) shares one statement vocabulary (`order`, `bracket`, `alert`, `log`, `debug`, `help`, and any action call). `GIVEN` is removed, `ALERT` is not a clause keyword, and `WHEN`/`DO` are one paired optional wrapper.
- The preamble is everything before `WHEN`; compiled JSON carries `preamble: list[dict]` (key omitted when empty). `help(<name>)` is Console-only and DEBUG-logged.
- Invariant: there is one vocabulary. Position decides whether a call is gated by a condition
(preamble vs `DO`). Call type decides how often a saved agent's preamble call runs.
  Pointers: [agents.js:3237](frontend/src/lib/command/grammars/agents.js#L3237) (leading `given` rejected), [agents.js:680](frontend/src/lib/command/grammars/agents.js#L680), [event_agents.py:593](backend/api/algo/event_agents.py#L593).
  Full history: CLAUDE_HISTORY.md.

**Saved cycle-agent preamble — per-type execution split; side effects once per activation (2026-10-23)** —
A SAVED agent's preamble runs in `run_cycle` via `_cycle_run_preamble()` ([agent_engine.py:3659](backend/api/algo/agent_engine.py#L3659)), before the `in_cooldown` short-circuit ([agent_engine.py:4118](backend/api/algo/agent_engine.py#L4118)). Per type:
- `help` and `debug(x)` run every cycle, never rate-limited, and make no DB claim.
- `alert` and non-debug `log` are windowed by the agent's own `cooldown_minutes` via `_cycle_preamble_alert_cooldown_ready()` ([agent_engine.py:3423](backend/api/algo/agent_engine.py#L3423)) on `Agent.preamble_alert_last_fired_at`.
- Everything else (`order`, `place_order`, `close_position`, `cancel_order`, and any other action) fires at most once per activation via the atomic claim in `_cycle_claim_preamble_activation()` ([agent_engine.py:3518](backend/api/algo/agent_engine.py#L3518)); a claim failure fails safe.
- `bracket` has no handler; it logs one WARNING per activation and is skipped ([agent_engine.py:3647](backend/api/algo/agent_engine.py#L3647)).
- Activation is a real inactive/paused → active transition in `_age_set_status` ([routes/agents.py:1209-1216](backend/api/routes/agents.py#L1209)), which NULLs both preamble markers. Editing an active agent's preamble does not re-arm it.
- A preamble-only statement's `conditions` are an always-true sentinel; `_cycle_agent_is_preamble_only()` ([agent_engine.py:3321](backend/api/algo/agent_engine.py#L3321)) returns before matches are buffered.
- Sim/bypass runs track these on `alert_state`, never the DB columns. Replay skips the whole preamble.
- Known gaps: `_age_validate_action_entries` ([routes/agents.py:1005](backend/api/routes/agents.py#L1005), [:1163](backend/api/routes/agents.py#L1163)) never validates `preamble`; MCP's `_res_flip_agent_status_db` ([routes/lab.py:1141](backend/api/routes/lab.py#L1141)) does not re-arm the one-shot; a preamble-only fire does not update `trigger_count`/`last_triggered_at`, so `/agents` shows "never fired" after its one-shot order went out.
- Invariant: a side-effecting preamble call never fires on a poll cycle. Only a real activation re-arms
it. Notification-shaped preamble entries are rate-limited by the agent's own cooldown. `help` and
`debug(x)` are never rate-limited.
  Tests: `backend/tests/test_agent_preamble_execution.py` (incl. `test_side_effecting_order_fires_exactly_once_across_multiple_poll_cycles`). Columns and migrations: [models.py](backend/api/models.py), `_migrate_agents_preamble*` ([database.py:1073](backend/api/database.py#L1073), [:1096](backend/api/database.py#L1096), [:1114](backend/api/database.py#L1114)); `actions_sim._replay_paper_trade`; `_age_set_status`; `test_side_effecting_order_fires_exactly_once_across_multiple_poll_cycles`. Full history: CLAUDE_HISTORY.md.

**`has_explicit_alert` — a DO-level `alert(...)` replaces the automatic rich alert (2026-10-23)** —
Set only when a `DO` clause compiles to a real `alert(...)` (a preamble alert does not set it). `run_cycle` ([agent_engine.py:4657-4660](backend/api/algo/agent_engine.py#L4657)) skips `_v2_send_rich_alert()` only when `has_explicit_alert is True and bool(agent.events)`.
- Console round-trip is sticky-false: `updateConsoleAgent()` ([consoleDispatch.js:550](frontend/src/lib/command/consoleDispatch.js#L550)) keeps the stored value only if it was already true, so a seed-style agent's `events` cannot silently flip to explicit-alert mode on a re-save.
- Pointers: [agents.js:5897](frontend/src/lib/command/grammars/agents.js#L5897) (DO-level `alert(...)` sets the flag), [events.py:425](backend/api/algo/events.py#L425), [events.py:461](backend/api/algo/events.py#L461) (tier threading).
- Opt-in: every existing row is `false`. Tests: `test_agent_preamble_execution.py::TestHasExplicitAlertStructWiring`, `frontend/src/lib/__tests__/consoleDispatch.test.js`. Full history: CLAUDE_HISTORY.md.

Invariant: a saved agent's breach-alert channel changes only through an explicit `alert(...)` in its
`DO`. Re-saving a row through Console must never flip `has_explicit_alert` by accident.

**Rich-alert ntfy priority must come from the REAL triggering agent's tier, never hardcoded or from the dispatcher's own (2026-10-16)** —
`RICH_ALERT_AGENT` ([event_agents.py](backend/api/algo/event_agents.py)) is a generic multiplexer; its ntfy priority is not its own.
- `_v2_send_rich_alert()` ([agent_engine.py](backend/api/algo/agent_engine.py)) threads the real agent's `tier` into the log extras; `_dispatch_agent()` resolves ntfy priority from that tier via `_TIER_TO_NTFY_PRIORITY` (with `"info": "low"`), unless the channel sets an explicit priority.
- Records without a `tier` fall through to `_send_channel`'s `agent.tier` fallback unchanged.
- Invariant: a generic multiplexer agent (one that renders OTHER agents' alerts) must never use its own tier/hardcoded
priority for a per-record notification — only the real triggering agent's tier.
  Tests: `test_alert_golden.py::test_rich_alert_priority_resolved_from_tracked_tier`, `test_notification_header_and_priority.py::TestTierToNtfyPriorityMapping`. Full history: CLAUDE_HISTORY.md.

**Every alert leads with its origin; manual-sentinel classification; two dead alert paths fixed (2026-10-23)** —
- `resolve_origin(agent_id, agent_name)` ([`alert_utils.py:535`](backend/shared/helpers/alert_utils.py#L535)) returns the real name or `"manual"`; `format_notification_header()` ([`alert_utils.py:568`](backend/shared/helpers/alert_utils.py#L568)) always emits origin as line 1. Every `event_agents.py` renderer routes through it.
- `_classify_order_origin_label()` ([`alert_utils.py:1017`](backend/shared/helpers/alert_utils.py#L1017)) uses `resolve_origin()`. The postback CANCELLED alert in `_opp_send_cancel_alert()` ([`orders.py:802-818`](backend/api/routes/orders.py#L802)) was once a dead `send_ntfy_alert` call; the `background.py` producers now log through the event pipeline.
- Known imprecision: `_render_error()` ([`event_agents.py:244`](backend/api/algo/event_agents.py#L244)) is not order-scoped. Summaries and `generic_notice` bodies lead with an identity line now; see "Alert message format" below for the verified scope.
  Pointers: [alert_utils.py:603](backend/shared/helpers/alert_utils.py#L603) (`Agent: {name} (#{id})`), [background.py:6203-6213](backend/api/background.py#L6203) (`TICKER_RECOVERED_AGENT`), [orders.py:802-818](backend/api/routes/orders.py#L802), [event_agents.py:244](backend/api/algo/event_agents.py#L244), [alert_utils.py:1017](backend/shared/helpers/alert_utils.py#L1017).
- Invariant: origin is always line 1 of every outbound message. A manual order shows the same origin
on every alert for that order, never `manual` on one and `[Agent]` on another.
  Full history: CLAUDE_HISTORY.md.

**Order display shows the same "Agent: manual / Agent: {name}" origin as alerts (2026-10-31)** —
`AlgoOrderInfo.agent_origin` ([`orders_helpers.py`](backend/api/routes/orders_helpers.py)) is resolved by the same `resolve_origin()` ([`alert_utils.py:608`](backend/shared/helpers/alert_utils.py#L608)) alerts use.
- Built in `_chase_row_to_info()` ([`orders.py:588`](backend/api/routes/orders.py#L588)) from `_fetch_agent_name_map()`; drafts always resolve to `"manual"`. Frontend: a separate `agent:` chip on `OrderCard.svelte`, distinct from the `origin:` chip (`order.source`).
- `agent_origin` defaults to `"manual"`, never `None`/`""`.
- Invariant: an order's displayed agent and that order's own alert "Agent: ..." line are resolved
by the identical function and can never disagree.
  Tests: `test_order_agent_origin_2026_10_31.py`, `orderCardAgentChip.test.js`, and
  `test_order_source_persistence.py` (`AlgoOrder.source` persistence behind the `origin:` chip). Full history: CLAUDE_HISTORY.md.

**Alert routing hygiene — chase re-quote suppression, self-alerted ERROR gate, masking (2026-10-23)** —
- A chase's own re-quote CANCELLED is recognised by `_opp_cancel_is_own_chase_requote()` ([`orders.py:909`](backend/api/routes/orders.py#L909)) and does not page; `_opp_send_cancel_alert()` ([`orders.py:940`](backend/api/routes/orders.py#L940)) gates on it. Fail-safe: a lookup error still alerts.
- Callers that already alert tag their log call `extra={"self_alerted": True}`; `_error_agent_self_alerted()` ([`event_agents.py:2173`](backend/api/algo/event_agents.py#L2173)) gates ERROR_AGENT only. Current callers: [`chase.py:2333-2341`](backend/api/algo/chase.py#L2333), [`actions_live.py:752-759`](backend/api/algo/actions_live.py#L752).
- Kite postback DB-write failures log at WARNING. Chase-path alerts mask account numbers at the source (`_ch_abort_ambiguous_place_timeout`), with defence in depth in `order_failure_messages()` ([`alert_utils.py:1045`](backend/shared/helpers/alert_utils.py#L1045)).
- Invariant: a routine, self-resolving chase event never pages the operator. A genuine cancel, error
or failure always does, and an account number never reaches a channel unmasked.
  Full history: CLAUDE_HISTORY.md.

**generic_notice HTML leak (2026-10-23; commit `cb9d24d0`) — superseded 2026-10-25** — Historical: an HTML-vs-plain slot split for `generic_notice` bodies. Telegram and ntfy are plain text now, so no HTML slot is built anywhere (see "Alert message format" below).
Invariant (historical, superseded 2026-10-25): a renderer that takes a body which may contain HTML
must split plain and HTML slots. It must never hand a tagged body to an escape-fallback path.
  Full history: CLAUDE_HISTORY.md.

**Alert channels resolved by a routing tree, not hardcoded per agent (2026-10-24)** — Seeded event agents carry a `priority` token, not a channel list. `resolve_channels()` in [alert_routing.py](backend/api/algo/alert_routing.py) ([:236](backend/api/algo/alert_routing.py#L236)) takes the first match of: (1) a `BREACH` record's `out[4]` channels; (2) non-empty `agent.events` ([event_agents.py:609](backend/api/algo/event_agents.py#L609)); (3) `_PER_SLUG_OVERRIDES` ([alert_routing.py:55](backend/api/algo/alert_routing.py#L55)); (4) `_TIER_DEFAULTS` ([alert_routing.py:183](backend/api/algo/alert_routing.py#L183)) on `priority`; (5) `CATCH_ALL_CHANNELS` ([alert_routing.py:222](backend/api/algo/alert_routing.py#L222)).
- Per-slug rows are required; the Alertmanager shape is specific rules first, general last. Empty `events` means "use the tree", not silence. Existing DBs keep stored `events` until a `SEED_VERSION` bump ([event_agents.py:1451-1458](backend/api/algo/event_agents.py#L1451)); fresh DBs insert `events=[]` ([event_agents.py:1446-1450](backend/api/algo/event_agents.py#L1446)).
- `USER_REGISTERED_AGENT` ([event_agents.py:1203](backend/api/algo/event_agents.py#L1203)) gets its tags from `_registration_alert_extra()` ([auth.py:258](backend/api/routes/auth.py#L258)). The 12 bare `routes/auth.py` calls carry `_AUTH_INTERNAL_TAGS` ([auth.py:215](backend/api/routes/auth.py#L215)) so they never fall back to alert shape.
- `AgentInfo.resolved_channels` ([routes/agents.py:160](backend/api/routes/agents.py#L160)) is additive display via `_event_agent_resolved_channels()` ([agents.py:631](backend/api/routes/agents.py#L631)); `events` is never written by the display path. `delete_agent()` ([agents.py:1599](backend/api/routes/agents.py#L1599)) refuses seeded event agents (`is_builtin_event`, [agents.py:170](backend/api/routes/agents.py#L170)). `SEED_VERSION` 2→3 activated the tree ([event_agents.py:1307](backend/api/algo/event_agents.py#L1307)).
- `agent ai refine` write-back guards: `_cmd_ai_refine` ([routes/agents.py:2053](backend/api/routes/agents.py#L2053)); `_ai_refine_actions_safe_to_write()` ([agents.py:902](backend/api/routes/agents.py#L902)); `_ai_refine_lifespan_safe_to_write()` ([agents.py:940](backend/api/routes/agents.py#L940)); `trade_mode` absent from `_AI_REFINE_WRITABLE_FIELDS` ([agents.py:721](backend/api/routes/agents.py#L721)).
- `Agent.priority` ([models.py:1223](backend/api/models.py#L1223)) is excluded from `compute_seed_spec_hash()` ([event_agents.py:1349](backend/api/algo/event_agents.py#L1349)). `log(name=..., tags=...)` stores `route_name`/`route_tags` ([actions.py:1290](backend/api/algo/actions.py#L1290)).
- `deploy-sync-alert` routes to the dedicated `telegram_deploy` channel only ([alert_routing.py:117-119](backend/api/algo/alert_routing.py#L117)).
- Invariant: a refine never removes a destructive action, downgrades lifespan, or flips trade mode unless the instruction names that field; the keyword checks only pick the message, the field and clamp-effect checks are the boundary.
- Invariant: the display path never writes `events`, and a seeded event agent cannot be deleted.
  Pointers: [event_agents.py:1303](backend/api/algo/event_agents.py#L1303) (`SEEDED_AGENTS`), [event_agents.py:1302](backend/api/algo/event_agents.py#L1302) (`UNROUTED_ALERT_AGENT`), [auth.py:884](backend/api/routes/auth.py#L884), [agent_ai.py:251](backend/api/algo/agent_ai.py#L251), [agent_ai.py:65](backend/api/algo/agent_ai.py#L65), [database.py:1158](backend/api/database.py#L1158), [event_agents.py:1307](backend/api/algo/event_agents.py#L1307), [scripts/alert_seed_audit.py](scripts/alert_seed_audit.py), [automation/+page.svelte](<frontend/src/routes/(algo)/automation/+page.svelte>), [event_agents.py:2959](backend/api/algo/event_agents.py#L2959).
- Invariant: channel selection lives in `alert_routing.py`, never in a detector agent's spec. Specific rules run before generic ones, and a record that resolves to nothing reaches the catch-all rather than being dropped. An alert must carry explicit `tags` and `alert_event`, so it is never alert-shaped by logger name.
- Alert-channel collapse (2026-10-25): 16 `kind='event'` detectors retired (deactivated, never deleted) and replaced by three generic channel agents (`alert-channel-telegram`/`-ntfy`/`-email`) plus `event_agents.ALERT_EVENT_DISPATCH`, derived (never retyped) from the retired specs. Seven stay dedicated: `agent-alert-rich`, `cycle-breach-alert`, `unrouted-alert-catch-all`, `deploy-sync-alert`, `market-summary`, `error-alert`, `visitor-report-alert`. Channel agents use `_dispatch_channel_agent()` and the `only_channel` param of `_dispatch_record_channels()`. Full design: `docs/specs/ALERT_AGENTS_DESIGN.md` §3.22.
- Invariant: a channel agent never sends a channel absent from its matched event's own verbatim
list, and `ALERT_EVENT_DISPATCH` is read, never hand-retyped, from the retired specs' own data.

**Amended 2026-12-03 (operator: "market open and close alerts should not reach email. exp day
and close alerts only should reach email.") — a `kind='cycle'` agent's own `events` field has
never controlled real delivery; this fix adds the opt-in mechanism that lets ONE cycle agent
narrow its channels without touching any other.** Confirmed live-incident finding, via a prod
`log_events` `channel-send-trace` read: EVERY cycle agent (BUILTIN_AGENTS threshold/notify-only
agent — every loss agent, every expiry agent, `market-open-nse`, `market-preclose-mcx-v2`,
`market-preclose-nonmcx`, all of them) renders through the ONE generic multiplexer,
`RICH_ALERT_AGENT`/`agent-alert-rich` ([event_agents.py:2521](backend/api/algo/event_agents.py#L2521)),
whose own fixed `_PER_SLUG_OVERRIDES["agent-alert-rich"]` row (telegram+ntfy+email, `gate: False`,
always-on) is what every cycle agent actually sent through — never that triggering agent's own
`events`. `market-open-nse`, whose stored `events` carries no email entry at all, still emailed on
its 2026-12-03 09:15 IST fire. The module's own docstring frames this table as "the ONE place a
`kind='event'` agent's rendered output resolves to a channel set" — a cycle agent was genuinely
out of its original scope.
- **Fix: an opt-in per-triggering-agent override, consulted only by the rich-alert renderer.**
  `alert_routing.override_for_slug(slug)` ([alert_routing.py](backend/api/algo/alert_routing.py))
  returns a deep copy of a `_PER_SLUG_OVERRIDES` row, or `None`. `event_agents.py:_render_rich_alert()`
  looks up `rec["extra"]["agent_slug"]` (already set unconditionally by `agent_engine.py`'s "Agent
  [...] alert recorded" log call) and, when a row exists, returns a 5-tuple with that row as `out[4]`
  — `_dispatch_agent()`'s own per-record channel path (`len(out) > 4`) — instead of the plain 4-tuple
  that falls back to `agent-alert-rich`'s blanket set. `None` (no row — the overwhelming majority of
  cycle agents) is a complete no-op: every agent without an explicit row (every loss/expiry agent
  included) keeps its exact pre-fix behavior.
- **Three new opt-out rows**, mirroring `agent-alert-rich`'s own shape minus `email` (telegram + ntfy,
  both `gate: False`, no hardcoded ntfy priority so tracked-tier resolution is unaffected):
  `market-open-nse`, `market-preclose-mcx-v2`, `market-preclose-nonmcx`.
- **The two directly-dispatched `kind='event'` agents lost email the ordinary way** (no cycle-agent
  mechanism needed — their own channel resolution already worked correctly): `market-status-alert`
  (`MARKET_STATUS_ALERT_AGENT["events"]`, `SEED_VERSION` 14→15) and `market-summary`
  (`_PER_SLUG_OVERRIDES["market-summary"]`, no DB migration needed — this table is read live).
- **Expiry alerts are unaffected, by design** — no opt-out row was added for any of the eight expiry
  agents (`expiry-day-{mcx,nse}-preclose-alert`, `expiry-day-{mcx,nse}-itm-auto-close`,
  `expiry-day-{mcx,nse}-morning-preview`, `expiry-{nfo,mcx}-risk-alert`); they keep reaching email
  through `agent-alert-rich`'s unchanged default.
- **Known-stale cosmetic field, left alone on purpose.** `market-preclose-mcx-v2`'s own `events` list
  in `agent_engine.py` still lists `email` — it is display-only for a cycle agent and was never the
  real control; editing it would be a no-op either way. Its `long_name` (which DOES force-sync to an
  already-seeded row) was corrected to drop "+email". No comparable display-string existed for
  `market-open-nse`/`market-preclose-nonmcx` (neither ever listed email in their shared defaults).
- Invariant: a cycle agent's real delivery channels are `agent-alert-rich`'s fixed set UNLESS that
  agent has an explicit row in the new opt-in sub-table, consulted only by `_render_rich_alert()` via
  `override_for_slug()` — adding a row there can only ever narrow ONE named agent, never any other.
  Tests: `backend/tests/test_market_open_close_email_routing_2026_12_03.py`,
  `backend/tests/test_alert_golden.py::test_summary_matches_the_pre_migration_dispatch`,
  `backend/tests/test_alert_routing.py`, `backend/tests/test_alert_routing_tree_activation.py`,
  `backend/tests/test_market_status_alert.py`.

**Alert message format — plain text everywhere, origin line first, dedicated deploy channel, forced email for action-required (2026-10-25)** —
- **Plain text, no HTML in Telegram or ntfy.** `_send_telegram()` ([alert_utils.py:218](backend/shared/helpers/alert_utils.py#L218)) sends no `parse_mode`; `dispatch_payload()` builds `telegram_msg` without markup ([alert_utils.py:682-685](backend/shared/helpers/alert_utils.py#L682)). Email keeps its HTML body (`_email_message`).
- `webhook/notify_deploy.py` is Telegram-only ([notify_deploy.py:106-110](webhook/notify_deploy.py#L106)).
- **Origin line first.** `format_notification_header()` ([alert_utils.py:587](backend/shared/helpers/alert_utils.py#L587)) emits `Agent:`/`Source:` as line 1; renderers in [event_agents.py](backend/api/algo/event_agents.py) (`_render_chase_cancel`, `_render_partial_gtt`, `_render_template_attach`, `_render_order_correction`, `_render_gtt_not_accepted`, `_render_error`) and `_render_order_failure` ([alert_utils.py:1085](backend/shared/helpers/alert_utils.py#L1085)) lead with it; MCP pings at [routes/lab.py:1141-1143](backend/api/routes/lab.py#L1141). See "Alert header layout" below.
  - Summaries lead with a process or agent identity (`Source: Market summary` from [background.py:8725-8730](backend/api/background.py#L8725); `Agent: {name} (#{id})` via the `send_summary` DSL action). `generic_notice` producers set `source_type="process"` ([background.py:6377](backend/api/background.py#L6377), [:6489](backend/api/background.py#L6489), [:6788](backend/api/background.py#L6788), [:8563](backend/api/background.py#L8563)).
- Visitor report Telegram body is plain text (`_summary_text()`, [backend/scripts/visitor_report.py:770](backend/scripts/visitor_report.py#L770)).
- **`telegram_deploy` channel.** `CHANNELS["telegram_deploy"]` ([event_agents.py:563](backend/api/algo/event_agents.py#L563)) reads `telegram_bot_token_deploy`/`telegram_chat_id_deploy`, falling back to `telegram_bot_token`/`telegram_chat_id`. Only `deploy-sync-alert` routes to it ([alert_routing.py:117-119](backend/api/algo/alert_routing.py#L117)).
- `partial-gtt-alert` ([alert_routing.py:70-73](backend/api/algo/alert_routing.py#L70)) and `template-attach-high` ([:80-83](backend/api/algo/alert_routing.py#L80)) list `telegram`; `gtt-not-accepted-alert` ([:153-155](backend/api/algo/alert_routing.py#L153)) is still ntfy-only.
- **Forced email for action-required records.** `_apply_action_required_email_gate()` ([event_agents.py:1847](backend/api/algo/event_agents.py#L1847)) appends `{"channel": "email", "enabled": True, "gate": False}` when `extra["action_required"] is True` and no email entry exists.
- **Alerts tab merges `alert`-tagged `LogEvent` rows.** `GET /api/admin/alerts/history` ([routes/alerts.py:222](backend/api/routes/alerts.py#L222)) merges `LogEvent` rows tagged `alert` via `_build_log_alert_stmt` ([routes/alerts.py:161](backend/api/routes/alerts.py#L161)) and `_log_event_to_alert()` ([:194](backend/api/routes/alerts.py#L194)). A merged row gets `id = -event.id` ([:201](backend/api/routes/alerts.py#L201)) so ids never collide with `AgentEvent`.
- Alert-worthy log lines carry the `alert` catalog token ([agent_grammar.yaml:1534](backend/config/grammars/agent_grammar.yaml#L1534)); `rich_alert` and `breach` are deliberately not tagged, since their `AgentEvent` rows already exist.
- **Logger name matters.** `alert_utils` is in `_SKIP_PREFIXES` ([log_store.py:29](backend/shared/helpers/log_store.py#L29)), so records logged through its own `logger` never reach `log_events` or dispatch. Dispatch-triggering logs use `_DISPATCH_LOGGER` ([alert_utils.py:93](backend/shared/helpers/alert_utils.py#L93)) instead (the same non-skip-listed name as `_EVENTS_LOGGER`).
- Invariant: any log call meant to trigger event-agent dispatch must use a logger name outside `_SKIP_PREFIXES`; `_DISPATCH_LOGGER`/`_EVENTS_LOGGER` is that one, shared convention — never log-and-dispatch through a module's own skip-listed `logger`.
  Tests: `test_log_store.py::test_order_failure_and_summary_records_reach_the_queue`; `backend/tests/test_alert_agent_dsl_examples.py` (illustrative fixtures).
  Pointers: [alert_utils.py:218](backend/shared/helpers/alert_utils.py#L218), [alert_utils.py:264-266](backend/shared/helpers/alert_utils.py#L264), [alert_utils.py:682-685](backend/shared/helpers/alert_utils.py#L682), [event_agents.py:452](backend/api/algo/event_agents.py#L452), [event_agents.py:501](backend/api/algo/event_agents.py#L501), [alert_utils.py:319](backend/shared/helpers/alert_utils.py#L319), [notify_deploy.py:77-87](webhook/notify_deploy.py#L77), [notify_deploy.py:106-110](webhook/notify_deploy.py#L106), [notify_deploy.py:90-91](webhook/notify_deploy.py#L90), [alert_utils.py:587](backend/shared/helpers/alert_utils.py#L587), [alert_utils.py:1085](backend/shared/helpers/alert_utils.py#L1085), [alert_utils.py:1126](backend/shared/helpers/alert_utils.py#L1126), [visitor_report.py:770](backend/scripts/visitor_report.py#L770), [event_agents.py:563](backend/api/algo/event_agents.py#L563), [event_agents.py:508-523](backend/api/algo/event_agents.py#L508), [alert_routing.py:117-119](backend/api/algo/alert_routing.py#L117), [alert_routing.py:70-73](backend/api/algo/alert_routing.py#L70), [alert_routing.py:80-83](backend/api/algo/alert_routing.py#L80), [alert_routing.py:153-155](backend/api/algo/alert_routing.py#L153), [event_agents.py:1847](backend/api/algo/event_agents.py#L1847), [event_agents.py:685](backend/api/algo/event_agents.py#L685), [event_agents.py:823](backend/api/algo/event_agents.py#L823), [routes/alerts.py:222](backend/api/routes/alerts.py#L222), [routes/alerts.py:161](backend/api/routes/alerts.py#L161), [routes/alerts.py:194](backend/api/routes/alerts.py#L194), [routes/alerts.py:201](backend/api/routes/alerts.py#L201), [routes/alerts.py:297](backend/api/routes/alerts.py#L297), [routes/alerts.py:315](backend/api/routes/alerts.py#L315), [agent_grammar.yaml:1534](backend/config/grammars/agent_grammar.yaml#L1534), [log_store.py:29](backend/shared/helpers/log_store.py#L29), [log_store.py:217](backend/shared/helpers/log_store.py#L217), [alert_utils.py:93](backend/shared/helpers/alert_utils.py#L93), [alert_utils.py:1193](backend/shared/helpers/alert_utils.py#L1193), [alert_utils.py:918](backend/shared/helpers/alert_utils.py#L918), [app_message.py:145-220](backend/shared/helpers/app_message.py#L145). Full history: CLAUDE_HISTORY.md.
- Invariant: an outbound Telegram or ntfy message is plain text with no markup. The identity line is line 1 of every event-renderer message. The only header-less fallback is a `dispatch_payload()` call with neither an agent pair nor a process pair. A deploy-sync notice reaches only `telegram_deploy`. An action-required record always reaches email. An Alerts-tab row never collides with an `AgentEvent` id.

**Trailing action-agent + alert-agent tag on every alert (2026-10-31; superseded in layout by the four-slot tag under "Alert identity SSOT")** —
`_send_channel(ch, out, agent, rec=None)` ([event_agents.py:649](backend/api/algo/event_agents.py#L649)) appends the tag line. Helpers in `event_agents.py`: `_alert_agent_source_slug()` (prefers the retired detector's `source_slug` so the 3 channel agents show one label), `_tag_token()` (sanitises to `[A-Za-z0-9_]+` for Telegram hashtags), `_agent_tag_line()` and `_agent_pill_html()` (email badges). Both action-agent values come from `resolve_origin()`.
- Invariant: an alert's displayed action-agent and alert-agent values are resolved by the identical
functions this module's other alert text already uses — never a second, independent lookup. A
collapsed alert type's 3 generic channel agents always agree on the SAME alert-agent label for one
record, via `source_slug`, never 3 different ones.
- `_relabel_agent_label_to_alert()` ([alert_utils.py:739](backend/shared/helpers/alert_utils.py#L739)) is a kept no-op (a single place to change the label back), with live callers at [:514](backend/shared/helpers/alert_utils.py#L514), [:517](backend/shared/helpers/alert_utils.py#L517) and [:984](backend/shared/helpers/alert_utils.py#L984).
- Re-deriving any of this entry's text costs real test-suite time: ~35 tests across `test_alert_golden.py` (incl. 2 SHA-pinned email-body hashes), `test_event_agents.py`, `test_alert_agent_dsl_examples.py` and `test_alert_channel_collapse.py` assert exact rendered text/hashes that must be regenerated from the real dispatch output, never hand-computed, whenever this wording changes.
  Full history: CLAUDE_HISTORY.md.

**Alert header layout — two lines on Telegram and ntfy, `Agent:`/`Source:` labels only (2026-11-03)** — Do not re-apply the one-line `Alert: {name} (#{id})` form without a fresh operator decision.
- Telegram and ntfy: identity on line 1 (`Agent: {name} (#{id})`, `Agent: manual`, `Agent #{id}`, or `Source: {process}[ triggered manually|by {agent}]`), `[SIM]`/`[REPLAY]` bracket and dual-tz timestamp on line 2 ([alert_utils.py:997-1008](backend/shared/helpers/alert_utils.py#L997)). `format_notification_header()` ([alert_utils.py:775-839](backend/shared/helpers/alert_utils.py#L775)) returns the two-line header.
- Email subject ([alert_utils.py:482-492](backend/shared/helpers/alert_utils.py#L482)) carries `Agent:`/`Source:` and branch/mode tags, and appends the timestamp only when not already present (2026-11-08).
- Email data `<td>` cells wrap ([alert_utils.py:2060-2063](backend/shared/helpers/alert_utils.py#L2060)); `<th>` stays `nowrap` ([:2046](backend/shared/helpers/alert_utils.py#L2046)).
- Invariant: on Telegram and ntfy, identity is line 1 and the timestamp is line 2. The only identity labels
are `Agent:` and `Source:`. The email subject never carries the timestamp twice.
  Tests: [test_alert_golden.py](backend/tests/test_alert_golden.py), [test_dispatch_payload_title_and_subject.py](backend/tests/test_dispatch_payload_title_and_subject.py), [test_rich_alert_custom_message.py](backend/tests/test_rich_alert_custom_message.py), [test_alert_header_identity_2026_11_03.py](backend/tests/test_alert_header_identity_2026_11_03.py). Full history: CLAUDE_HISTORY.md.

**Email DSL table cells wrap instead of overflowing (2026-11-18, commit `31a7c505`)** — Email DSL table cells wrap their text so a forced `table-layout:fixed` cannot spill past the background.
- [`format_html_table.py`](backend/api/algo/grammar_tokens/format_html_table.py) `_html_table()`: `th_style` ([`:45`](backend/api/algo/grammar_tokens/format_html_table.py#L45)), `td_style` ([`:51`](backend/api/algo/grammar_tokens/format_html_table.py#L51)) and `td_total_style` ([`:61`](backend/api/algo/grammar_tokens/format_html_table.py#L61)) use wrapping, not `nowrap`; `td_alt_style` ([`:53`](backend/api/algo/grammar_tokens/format_html_table.py#L53)) inherits by `str.replace`.
- Invariant: a table-cell `white-space` wrap fix must be applied to every style literal in the function,
including a total or alternating row that does not inherit from the base. Otherwise the overflow
resurfaces only in the unfixed variant's rows.
  Full history: CLAUDE_HISTORY.md.

**Alert-agent consolidation — `gtt-orphan-cancelled-alert` and `app-message-alert` folded into `ALERT_EVENT_DISPATCH`; `expiry-nfo-risk-alert` absorbs `expiry-mcx-risk-alert` (2026-11-19; commit `220ed4fb`)** — Second fold of the 2026-10-25 alert-channel collapse. The mechanism is unchanged. A retired detector's spec goes into `_COLLAPSED_DETECTOR_SPECS` ([event_agents.py:2988](backend/api/algo/event_agents.py#L2988)), and `ALERT_EVENT_DISPATCH` is derived from it, never retyped. Counts: `SEEDED_AGENTS` 16→14, `ALERT_EVENT_DISPATCH` 18→20, `SEED_VERSION` 10→11 ([event_agents.py:2792](backend/api/algo/event_agents.py#L2792)).
- **Folded.** `gtt-orphan-cancelled-alert` ([event_agents.py:2746](backend/api/algo/event_agents.py#L2746)) and `app-message-alert` now dispatch through the three generic channel agents.
- **Stays dedicated.** `draft-sweep-alert` ([event_agents.py:2770](backend/api/algo/event_agents.py#L2770)) sends only to `telegram_info`. The channel agents' `only_channel` filter is an exact match, so that channel is unreachable through them. Same reason `visitor-report-alert`, `deploy-sync-alert` and `market-summary` stay dedicated. The exclusion comment sits above `_COLLAPSED_DETECTOR_SPECS` ([event_agents.py:3004](backend/api/algo/event_agents.py#L3004)).
- **`app-message-alert` needed a per-slug row first.** It had none and resolved via `_TIER_DEFAULTS["high"]`. Folding it without an override would have sent every CRITICAL AppMessage to zero channels, reopening the 2026-11-08 bug that `APP_MESSAGE_AGENT` exists to fix. The `_PER_SLUG_OVERRIDES` row was added first ([alert_routing.py:227](backend/api/algo/alert_routing.py#L227), rationale at [:217-226](backend/api/algo/alert_routing.py#L217)).
- **`expiry-nfo-risk-alert` absorbs `expiry-mcx-risk-alert`.** The NFO row was edited in place, not replaced by a new slug. Its condition is now `any[nfo_tree, mcx_tree]` ([agent_engine.py:2700](backend/api/algo/agent_engine.py#L2700)). Each branch keeps its own exchange-scoped pre-close suppression leaf. A shared outer suppression would let one exchange's pre-close window silence the other exchange's breach. `expiry-mcx-risk-alert` is removed from `_EXPIRY_RISK_AGENTS` ([agent_engine.py:2682-2698](backend/api/algo/agent_engine.py#L2682)).
- **Why in-place.** `_ae_prune_retired_builtins()` ([agent_engine.py:3536](backend/api/algo/agent_engine.py#L3536)) DELETES rows. The event-agent path only deactivates. Editing one slug in place keeps one row's history. Two new slugs would have lost both rows' history.
- **Upgrade trigger.** `_AE_CONTENT_MATCHED_COND_MIGRATIONS["expiry-nfo-risk-alert"]` ([agent_engine.py:3377](backend/api/algo/agent_engine.py#L3377)) holds the pre-merge `all[...]` tree. An already-seeded row still in that shape is force-upgraded. An operator-customised row is left alone.
- *Amended 2026-11-27 — the "`expiry-nfo-risk-alert` absorbs `expiry-mcx-risk-alert`" claim above
  is stale. `expiry-mcx-risk-alert` is LIVE again as its own exchange-pure agent. It was split back
  out 2026-11-26 (see "Amended 2026-11-26 — split exchange-pure" in the expiry section). Its spec is
  [agent_engine.py:3086](backend/api/algo/agent_engine.py#L3086), with topic `expiry_warning_mcx`
  at [:3090](backend/api/algo/agent_engine.py#L3090). The NFO-only `expiry-nfo-risk-alert` keeps
  its own topic `expiry_warning_nfo`. The absorb-and-retire described above is historical only.
  The split added its own value-gated migration for `name`, `description` and `topic`
  ([agent_engine.py:4238](backend/api/algo/agent_engine.py#L4238), `_ae_sync_expiry_risk_alert_split`).
  It touches only rows still at the exact pre-split stock values.
- Invariant: a builtin-agent slug removed from its own spec table is PRUNED (deleted), not deactivated. Prefer an in-place edit over a fresh slug whenever one row's history is worth keeping. A collapsed event-agent spec with no per-slug channel override must get one before the fold, or its dispatch channel list silently defaults to empty.

**Alert-agent audit, all 4 waves — every direct-send alert path converted to log+dispatch (2026-11-03)** — Every alert is generated by logging a tagged record through `_DISPATCH_LOGGER` and letting an `event_agents.py` agent render and route it. No `SEED_VERSION` bump was needed for brand-new slugs.
- Converted: 05:35 market-status report (`MARKET_STATUS_ALERT_AGENT`, `market-status-alert`); the `notify=` action param (later removed 2026-11-12, commit `0216d534`); the postback CANCELLED alert (`ORDER_CANCELLED_AGENT`, `_render_order_cancelled()`, which always renders a header since an order-scoped alert always has an actor). Wave 0 fixed headers for `send_summary()` and the `generic_notice` producers.
- Invariant: every alert in the system is now generated by logging a tagged record and letting
  `event_agents.py` render + route it — there is no remaining path that calls
  `_send_telegram`/`send_ntfy_alert`/`send_email`/`send_telegram_info` directly from outside
  `alert_utils.py`'s own low-level senders and `event_agents.py`'s channel dispatch. A future alert
  path must follow this same log-then-dispatch pattern, never add a new direct-send call site.
  Pointers: [actions_live.py](backend/api/algo/actions_live.py) (`_action_live_send_market_status`), [actions.py](backend/api/algo/actions.py) (`_al_notify_channels_for_log`, `_al_maybe_notify_action`), [orders.py](backend/api/routes/orders.py) (`_opp_cancel_alert_identity`, `_opp_send_cancel_alert`), [event_agents.py:2308](backend/api/algo/event_agents.py#L2308) (`ORDER_CANCELLED_AGENT`), [event_agents.py:596](backend/api/algo/event_agents.py#L596) (`_render_order_cancelled`), [alert_utils.py](backend/shared/helpers/alert_utils.py) (`send_summary`). Tests: `test_alert_header_identity_2026_11_03.py`, `test_market_status_alert.py`, `grammar_tokens/test_action_send_market_status.py`, `test_actions_notify.py`, `test_alert_routing_hygiene_2026_10_23.py`, `test_order_lifecycle_gaps.py`, `test_seeded_event_agents_frontend_fixture.py` (`:84`), `agentsEventAgentsRoundTrip.test.js`.

**No fabricated "manual" identity; `APP_MESSAGE_AGENT` ends a silent CRITICAL drop; explicit alert-agent label (2026-11-08)** —
- Unknown is not manual: `resolve_source()` ([alert_utils.py:733-734](backend/shared/helpers/alert_utils.py#L733)) renders `unknown` when the record has neither identity key; only a key present with `None` means manual.
- `APP_MESSAGE_AGENT` (`app-message-alert`, [event_agents.py:2309](backend/api/algo/event_agents.py#L2309)) gives CRITICAL app messages a real channel; `_route_sinks()` ([app_message.py:145-220](backend/shared/helpers/app_message.py#L145)) tags them `alert` with `self_alerted: True`. Test: `test_app_message_critical_delivery.py`.
- The dispatching agent's own label comes from `_resolve_tag_labels()` ([event_agents.py:1200](backend/api/algo/event_agents.py#L1200)): `#via_<slug>` for Telegram/ntfy, an `Alert agent:` pill for email.
- Several seeded renderers with no live producer are kept on purpose ([event_agents.py:2134](backend/api/algo/event_agents.py#L2134), [:2145](backend/api/algo/event_agents.py#L2145), [:2073](backend/api/algo/event_agents.py#L2073), [:2330](backend/api/algo/event_agents.py#L2330)); `order_correction` is live ([order_poll.py:213](backend/api/algo/order_poll.py#L213)).
- Invariant: an identity is never fabricated. A record with no identity key renders `unknown`, and only a
  key present with a `None` value renders `manual`. *Amended 2026-11-12:* a CRITICAL `alert_event` record is now consumed by an active agent or falls through to ERROR_AGENT, so it no longer depends on a seeded match. The alert-agent label is resolved by `_resolve_tag_labels()` only, never by a
  second lookup.
  Pointers: [alert_utils.py:733-734](backend/shared/helpers/alert_utils.py#L733), [event_agents.py:2173](backend/api/algo/event_agents.py#L2173), [app_message.py:145-220](backend/shared/helpers/app_message.py#L145), [event_agents.py:2352](backend/api/algo/event_agents.py#L2352), [event_agents.py:2134](backend/api/algo/event_agents.py#L2134), [event_agents.py:2145](backend/api/algo/event_agents.py#L2145), [event_agents.py:2073](backend/api/algo/event_agents.py#L2073), [event_agents.py:2330](backend/api/algo/event_agents.py#L2330), [order_poll.py:213](backend/api/algo/order_poll.py#L213), [event_agents.py:1200](backend/api/algo/event_agents.py#L1200), [event_agents.py:1016](backend/api/algo/event_agents.py#L1016), [event_agents.py:1198-1202](backend/api/algo/event_agents.py#L1198), [event_agents.py:1213](backend/api/algo/event_agents.py#L1213), [event_agents.py:1235-1240](backend/api/algo/event_agents.py#L1235), [alert_utils.py:1017](backend/shared/helpers/alert_utils.py#L1017), [event_agents.py:2352](backend/api/algo/event_agents.py#L2352). Tests: `test_resolve_source_2026_11_06.py`, `test_app_message_critical_delivery.py`.
  Full history: CLAUDE_HISTORY.md.

**Action-layer channel naming removed; alert agents are the only senders (commit `0216d534`, 2026-11)** —
Action agents and producers only log a tagged record; a seeded alert agent matches it, resolves channels via `alert_routing.py`, and sends.
- `notify=[...]` is removed; `_age_validate_action_entries` ([routes/agents.py](backend/api/routes/agents.py)) rejects it; `_migrate_agents_strip_notify_from_actions()` ([database.py:1278](backend/api/database.py#L1278)) strips stored values. `alert(...)`, `Agent.events` and `has_explicit_alert` remain the alert agent's own channel mechanism.
- Invariant: an action or producer never names a delivery channel. Only `alert_routing.py` does, and
  only an alert agent sends.

**Alert pipeline, third round — `order_failure` header, tag and Alerts row agree; CRITICAL `app_message` identity; `_error_agent_self_alerted` fall-through (2026-11-12)** —
- `order_failure` header, trailing tag and Alerts row all read `Source: Order failure ...` from the record's `extra` ([alert_utils.py:1616-1617](backend/shared/helpers/alert_utils.py#L1616)).
- CRITICAL `app_message` carries `source_type="process"`, `source_name="App message"` and a header ([app_message.py:254](backend/shared/helpers/app_message.py#L254), [event_agents.py:544-571](backend/api/algo/event_agents.py#L544)). `APP_MESSAGE_AGENT`'s `min_level` is INFO ([event_agents.py:2352](backend/api/algo/event_agents.py#L2352)).
- `_error_agent_self_alerted(agent, rec, all_agents=None)` ([event_agents.py:2173](backend/api/algo/event_agents.py#L2173)) skips ERROR_AGENT for a CRITICAL `alert_event` record only when another active agent's conditions match it ([:1830](backend/api/algo/event_agents.py#L1830)); otherwise the record falls through to ERROR_AGENT. Known test gap: no dedicated test pins the fall-through by name (`test_alert_routing_hygiene_2026_10_23.py:440` covers the skip).
- Notify-strip migration also covers `preamble` ([database.py:1278](backend/api/database.py#L1278)); `_age_validate_preamble_entries()` ([routes/agents.py:1301](backend/api/routes/agents.py#L1301)) runs on create and PATCH.
- Invariant: every alert identity is resolved from the record's `extra` through `resolve_source()`, so a
  header, its trailing tag and its Alerts row cannot disagree. A CRITICAL `alert_event` record is either
  consumed by an active agent or falls through to ERROR_AGENT. It is never dropped on the assumption
  that a consumer exists.
  Tests: `test_alert_golden.py::test_order_failure_golden_text_channels_and_html`, `test_app_message_critical_delivery.py` (both the identity-line and INFO-deploy tests), `test_app_message.py::test_route_sinks_logs_tagged_record_on_deploy_tag`, `test_migrate_agents_strip_notify.py::test_migrate_agents_strip_notify_also_covers_preamble_shape`, `test_actions_notify.py::test_age_validate_preamble_entries_rejects_notify_key`, `test_alert_routing_hygiene_2026_10_23.py:440`.
  Pointers: [alert_utils.py:1505](backend/shared/helpers/alert_utils.py#L1505), [alert_utils.py:1445-1446](backend/shared/helpers/alert_utils.py#L1445), [alert_utils.py:1567](backend/shared/helpers/alert_utils.py#L1567), [alert_utils.py:1616-1617](backend/shared/helpers/alert_utils.py#L1616), [app_message.py:254](backend/shared/helpers/app_message.py#L254), [app_message.py:241](backend/shared/helpers/app_message.py#L241), [event_agents.py:544-571](backend/api/algo/event_agents.py#L544), [event_agents.py:567-570](backend/api/algo/event_agents.py#L567), [event_agents.py:1738](backend/api/algo/event_agents.py#L1738), [event_agents.py:1540](backend/api/algo/event_agents.py#L1540), [event_agents.py:1830](backend/api/algo/event_agents.py#L1830), [event_agents.py:1930](backend/api/algo/event_agents.py#L1930), [event_agents.py:813-864](backend/api/algo/event_agents.py#L813), [routes/agents.py:1301](backend/api/routes/agents.py#L1301), [routes/agents.py:1510](backend/api/routes/agents.py#L1510), [routes/agents.py:1665](backend/api/routes/agents.py#L1665).
  Full history: CLAUDE_HISTORY.md.

**Temporary delivery trace on `_send_channel()` — audit-only, remove once answered (2026-11-18, commit `ff424d33`)** —
`_send_channel()` ([`event_agents.py:1277`](backend/api/algo/event_agents.py#L1277)) logs an INFO trace on channel success and a WARNING on failure, through `_EVENTS_LOGGER`. The block is marked TEMPORARY ([:1283](backend/api/algo/event_agents.py#L1283), [:1398-1425](backend/api/algo/event_agents.py#L1398)); remove it once the audit question is answered.
- Invariant: a delivery trace is never alert-shaped, or it feeds back
into the alert pipeline.
  Pointers: [event_agents.py:1294](backend/api/algo/event_agents.py#L1294), [event_agents.py:1431](backend/api/algo/event_agents.py#L1431), [event_agents.py:1443](backend/api/algo/event_agents.py#L1443).
  Full history: CLAUDE_HISTORY.md.

**Alert identity SSOT — `resolve_source()` separates "who triggered it" from "which process produced it" (2026-11-06)** —
Three independent identity roles, each with one resolver: action/trigger (`resolve_origin()`, [alert_utils.py:608](backend/shared/helpers/alert_utils.py#L608)); process (`resolve_source()`, [alert_utils.py:665](backend/shared/helpers/alert_utils.py#L665), from the record's `source_type`/`source_name`); alert agent (`_alert_agent_source_slug()`, [event_agents.py](backend/api/algo/event_agents.py)).
- `resolve_source(extra)` returns `(label_word, label_sentence, process_tag, action_tag)`. Branch 1 (`source_type` in `process`/`error` with a `source_name`) gives `Source: {process}` with the trigger folded into one sentence (`triggered manually` / `triggered by {agent}`); the trigger is resolved only when an `agent_id`/`agent_name` KEY is present. Branch 2 gives `Agent: ...`, or `unknown` when neither key is present.
- `format_notification_header()` ([alert_utils.py:753](backend/shared/helpers/alert_utils.py#L753)) only renders what `resolve_source()` returns; `dispatch_payload()` resolves identity via `_dp_resolve_identity()` ([alert_utils.py:820](backend/shared/helpers/alert_utils.py#L820)).
- Order-scoped renderers (`_render_chase_cancel`, `_render_partial_gtt`, `_render_template_attach`, `_render_order_correction`, `_render_gtt_not_accepted`, `_render_order_cancelled` at [event_agents.py:596](backend/api/algo/event_agents.py#L596)) pass `trigger_known=_order_scope_trigger_known(x)` ([event_agents.py:884-899](backend/api/algo/event_agents.py#L884)). `_render_order_correction`'s process name is `source.replace("-", " ")` ([order_poll.py:247](backend/api/algo/order_poll.py#L247)).
  Full history: CLAUDE_HISTORY.md.
- ERROR_AGENT catch-all: `_render_error()` ([event_agents.py:674](backend/api/algo/event_agents.py#L674)) takes its process name from the logger via `_error_catch_all_extra()` ([event_agents.py:902](backend/api/algo/event_agents.py#L902)), the same helper that feeds the trailing tag. An error is never "manual" unless it carries a real identity.
- Background producers log a literal `source_type="process"` plus `source_name` and never pass an identity key: ticker recovered/degraded ([background.py:6377](backend/api/background.py#L6377), [:6489](backend/api/background.py#L6489)), visitor report ([background.py:6788](backend/api/background.py#L6788)), deploy sync ([background.py:8563](backend/api/background.py#L8563)), market summary ([background.py:8725-8730](backend/api/background.py#L8725)), market status ([action_send_market_status.py:237](backend/api/algo/grammar_tokens/action_send_market_status.py#L237)). The renderer decides `trigger_known` by key presence (`_order_scope_trigger_known()`, [event_agents.py:1028](backend/api/algo/event_agents.py#L1028)), so such a producer never renders "triggered manually".
  Full history: CLAUDE_HISTORY.md.

**REMOVED — GTT unverified-tracked log identity (2026-11).** Its producer went with the Bracket/Template/GTT removal; the identity-model rule is unchanged — full history: CLAUDE_HISTORY.md.

**Trailing tag — four independent slots, deduped across all four (`_agent_tag_line` / `_agent_pill_html`).** Slots are action/manual, process, alert-agent and log-level.
- `_resolve_tag_labels()` ([event_agents.py:1200](backend/api/algo/event_agents.py#L1200)) builds the four labels for both Telegram/ntfy and email, so the channels cannot diverge. A slot that does not apply is omitted. `_dedup_source_labels()` ([event_agents.py:966](backend/api/algo/event_agents.py#L966)) drops repeats by tag token.
- The log-level slot is `_level_tag_for()` ([event_agents.py:948](backend/api/algo/event_agents.py#L948)). The ERROR_AGENT catch-all uses `_tag_source_extra()` ([event_agents.py:925](backend/api/algo/event_agents.py#L925)), gated on the render key.

**Log-level tag from the real tier (`0cbf300d`).** `_v2_send_rich_alert()` ([agent_engine.py:1896](backend/api/algo/agent_engine.py#L1896)) logs at the firing agent's tier level (`critical`→CRITICAL … `low`/`info`→INFO, [agent_engine.py:1887-1894](backend/api/algo/agent_engine.py#L1887)), never DEBUG, and sets `self_alerted=True` so `ERROR_AGENT` does not double-alert.

**Superseded and known gaps (2026-11-08).** Older "Alert identity" notes that named a fabricated `Agent: manual` line, a borrowed agent lookup, or the two-slot tag are superseded by the entries above. Remaining residual: the `tg_html` parameter name in `_mcp_ping` ([routes/lab.py:1119](backend/api/routes/lab.py#L1119)) is naming-only; dead renderers listed under "Deliberately kept" above are intentionally kept. Full detail: CLAUDE_HISTORY.md.
  Pointers: [event_agents.py:1026](backend/api/algo/event_agents.py#L1026), [event_agents.py:1046](backend/api/algo/event_agents.py#L1046), [event_agents.py:440](backend/api/algo/event_agents.py#L440), [event_agents.py:1847](backend/api/algo/event_agents.py#L1847), [event_agents.py:239](backend/api/algo/event_agents.py#L239), [event_agents.py:1200](backend/api/algo/event_agents.py#L1200), [event_agents.py:1028](backend/api/algo/event_agents.py#L1028), [alert_utils.py:646](backend/shared/helpers/alert_utils.py#L646), [alert_utils.py:855](backend/shared/helpers/alert_utils.py#L855), [alert_utils.py:820](backend/shared/helpers/alert_utils.py#L820), [alert_utils.py:1212](backend/shared/helpers/alert_utils.py#L1212), [alert_utils.py:1498-1499](backend/shared/helpers/alert_utils.py#L1498), [routes/auth.py:289](backend/api/routes/auth.py#L289), [template_attach.py:2129](backend/api/algo/template_attach.py#L2129) (removed 2026-11).

Invariant: every alert identity line and every trailing tag is resolved by `resolve_source()` and
`resolve_origin()`. No renderer or producer may compose a second, independent identity. A background
process is never shown as `Agent: manual`, and never as a fabricated trigger. A "triggered manually"
or "triggered by" phrase appears only when a real trigger key is present on the record. The header and
the trailing tag always agree, because both read the same `extra` dict through the same function.

**MCX spot resolution — a transient 4a quote failure never swaps the contract (2026-10-25; commit `21f74618`)** — `_resolve_commodity_spot()` ([`options_helpers.py:191`](backend/api/routes/options_helpers.py#L191)) resolves the MCX future in priority order: option_symbol contract ([:209](backend/api/routes/options_helpers.py#L209)), then `expiry_hint` ([:213](backend/api/routes/options_helpers.py#L213)), then front-month ([:215](backend/api/routes/options_helpers.py#L215)). Step 4b is skipped whenever `resolved_via_option_symbol` is set ([:240](backend/api/routes/options_helpers.py#L240)); a 4a failure falls through to the caller's last-resort spot source.
- Invariant: a transient quote failure changes the price's availability, never which contract anchors it.
  Full history: CLAUDE_HISTORY.md.

**F&O order qty convention** — API now accepts LOTS as input for instruments with 

**Alert evaluation and latching (2026-09)** — Agent condition evaluation in [`backend/api/algo/agent_engine.py`](backend/api/algo/agent_engine.py) enforces missing-vs-zero, per-leaf latching and deploy-survival hydration.

  **Missing-vs-zero convention:** Adapters and grammar resolvers return `None`, not `0`, for a genuinely absent funds/margin field. Applied to RAW broker columns (`cash`, `sod_cash`, `avail_margin`, `used_margin`, `collateral` via `_num_or_none()`, [`grammar.py:76–86`](backend/api/algo/grammar.py#L76-L86)); Dhan/Groww use `_dhan_num_or_none()` ([`dhan.py:1591–1601`](backend/brokers/adapters/dhan.py#L1591-L1601)) and `_gf_or_none()` ([`groww.py:1475–1490`](backend/brokers/adapters/groww.py#L1475-L1490)).
  - Extended to display routes: `FundsRow` fields are `float | None` ([`routes/funds.py`](backend/api/routes/funds.py)); frontend `fundsAggregate.js` returns `null` only when `fundRows` is empty; `fmtMoney` renders `null → '—'`.
  - Invariant: a missing broker field survives the API response and is preserved in `FundsRow`; frontend null-guard (`fmtMoney` line 579) renders `null → '—'`.

  
  **Per-leaf latch with hysteresis and escalation:** `_V2_LATCH`, keyed by `(agent_slug, metric, scope, account)`, holds one latch per leaf per account. Recovery re-arms only past the band `thr − worse_dir × 0.2 × |thr|` (`_v2_recovered_past_band()`, [`agent_engine.py:86–105`](backend/api/algo/agent_engine.py#L86-L105)). Escalation uses `_v2_leaf_should_fire()` ([`agent_engine.py:108–151`](backend/api/algo/agent_engine.py#L108-L151)). `_v2_apply_recovery()` runs every tick, before escalation gating. An absent key (fetch timeout/failure/empty frame) is never treated as recovered.
  
  **Deploy-survival hydration:** `_v2_hydrate_latch()` ([`agent_engine.py:2170`](backend/api/algo/agent_engine.py#L2170)) seeds `_V2_LATCH` once per process from today's `agent_events` rows (`triggered` and `triggered_suppressed`) via `_hydrate_latch_from_rows()` ([`agent_engine.py:206–230`](backend/api/algo/agent_engine.py#L206-L230)). `_maybe_reset_v2_state()` wipes the latch at trading-day rollover.
  
  **Cash token.** The `cash` metric reads live available cash (`live_cash`, [`routes/funds.py:31`](backend/api/routes/funds.py#L31)); `sod_cash` keeps the start-of-day reading.

  **Kind classification must consider the leaf's operator (2026-09-28, commit 36aba654).** `_v2_derive_kind(metric, op)` ([`backend/api/algo/agent_engine.py`](backend/api/algo/agent_engine.py)) classifies a floor breach only for `<`/`<=`. `_v2_format_threshold()` renders `abs() >= 1e8` as `"n/a"`. Scheduled info-tier agents (`fire_at_time` set) render as `"{agent.name} — Scheduled — {fire_at_time} IST"`.
  - Invariant: alert kind classification must never treat a schedule-only sentinel as a real threshold breach.
  Full history: CLAUDE_HISTORY.md.

**Market daily window** — 08:00–23:31 IST. Ticker stops at 23:31; closed window 23:31→08:00 IST —
routes serve the `daily_book` snapshot only. Settlement snapshots (NON-MCX 15:45, MCX 23:45) write
`ltp` and never touch `prev_close`. The 08:00 job `fix_daily_book_prev_close()`
([`daily_snapshot.py:1166`](backend/api/algo/daily_snapshot.py#L1166), scheduled from
`_ds_tick_prev_close_fix` at [`background.py:3463`](backend/api/background.py#L3463)) no longer sets
`prev_close` in normal operation: its UPDATE ([`daily_snapshot.py:1239-1250`](backend/api/algo/daily_snapshot.py#L1239))
matches zero rows, because snapshots written 00:00–07:59 belong to the prior session
([`expiry_freeze.py:180`](backend/api/algo/expiry_freeze.py#L180)). Its live role is catch-up, gated by
`_pcf_marker_date()` ([`background.py:3133`](backend/api/background.py#L3133)) and
`_sg_recover_close_reset()` ([`background.py:3177`](backend/api/background.py#L3177)).
Invariant: a late 08:00 catch-up must never overwrite that day's EOD `ltp`; `_pcf_eod_already_fired_today(today)` enforces this, with a DB-existence fallback on `kind IN ('holdings','positions')`.
Full incident history: CLAUDE_HISTORY.md.

**`close_settled` double-fire on midnight rollover (2026-10-20)** — A bare calendar-date rollover
used to clear `_settled_fired`, re-firing settlement after midnight and writing a second row with a
`prev_close` equal to `ltp`. The rollover reset is deleted; `_hydrate_from_audit()` restores state from
`MarketLifecycleEvent` rows once per process. Pointers: [`market_lifecycle.py:158-173`](backend/api/algo/market_lifecycle.py#L158),
[`:203`](backend/api/algo/market_lifecycle.py#L203), [`:229`](backend/api/algo/market_lifecycle.py#L229),
[`:315`](backend/api/algo/market_lifecycle.py#L315), [`daily_snapshot.py:1403-1416`](backend/api/algo/daily_snapshot.py#L1403),
[`background.py:3377-3378`](backend/api/background.py#L3377); test `test_no_dead_last_seen_date_field`.
Invariant: settlement is re-armed only by the open and close transitions, never by a calendar-date rollover.
Downstream: `positions.py:_positions_snapshot`'s closed-hours qty=0 keep-filter uses a floor-walked
`db.date >= :today_ist` (never bare `now.date()`, never `=`), so flat positions stay visible overnight.
Deploy coupling: ship `5295f432` with `a3a88aac` + `047aaf9e`, `4b2b4f17` with `2220074d`, `2a549a3d` with `8b4f516e`, `0b203d07` with `fdfa37a5`.
Open: the 2026-09-07→09-18 `ltp`/`prev_close` disagreement cluster is not covered by this fix; monitor with the comparison in [`.claude/PLAN.done37.md`](.claude/PLAN.done37.md).
Full incident history: CLAUDE_HISTORY.md.

**Single arbitrated source per field (Pulse, 2026-10-20, commits `9a983ca5`, `8d6be90e`)** — When one
row shows fields that must move together (`ltp`, `close`, `change_pct`, `day_pnl`), exactly one
arbitrated primary source feeds each field. Any secondary channel (REST batch quote, raw broker OHLC,
a bespoke copy of the apply logic) is fallback-only.

| Field | Primary source | Fallback-only |
|---|---|---|
| Positions/Holdings `ltp` | SSE tick via `symbolStore` (`snap.ltp`) | REST batch quote (`liveQ.ltp`) |
| Day P&L % denominator (`_prev_market_value`) | Backend `prev_close`, accumulated per leg in `_prevCloseSsot` / `_prevCloseHoldSsot` ([`pulseUnified.js:455`](frontend/src/lib/data/pulseUnified.js#L455), [`:567`](frontend/src/lib/data/pulseUnified.js#L567)) | `\|avg × qty\|` cost basis when no leg has a prior settlement ([`finalizeRows`, `pulseUnified.js:836-840`](frontend/src/lib/data/pulseUnified.js#L836)) |
| Underlying-anchor row fields | `_applyQuoteFields(row, snap, q)` at [`pulseUnified.js:712`](frontend/src/lib/data/pulseUnified.js#L712) and [`:730`](frontend/src/lib/data/pulseUnified.js#L730), the same entry point real rows use | None. The bespoke `_applyUnderlyingQuoteFields` is deleted |

`row.close` stays live-quote-sourced for bid/ask/depth display and is deliberately not the Day P&L %
denominator. **Two columns are headed "Chg %"**: the left grid `change_pct` column
([`pulseColumns.js:496`](frontend/src/lib/data/pulseColumns.js#L496)) is the raw symbol day-change
(no qty, live-quote-sourced by design); the right-grid `day_pnl_pct` column
([`pulseColumns.js:643`](frontend/src/lib/data/pulseColumns.js#L643)) is Day P&L ÷ prev market value,
and it is the one this fix changes. Movers keep their own poller and are not consolidated. Spec:
PULSE_SPEC §11.3.

**Market open/close determination — one call path for display routes; order paths prewarmed (2026-10-20)** —
One helper, `_segment_is_open(seg_cfg, now)` ([date_time_utils.py:304](backend/shared/helpers/date_time_utils.py#L304))
over `is_market_open()` ([`:217`](backend/shared/helpers/date_time_utils.py#L217)), backs the display, status,
quote and movers routes (`/market/status` [routes/market.py:177-178](backend/api/routes/market.py#L177),
watchlist movers [routes/watchlist.py:1404-1405](backend/api/routes/watchlist.py#L1404)). Gate-shaped dicts keep
their per-date hours in `background.py` (`_perf_probe_open_segments`, `_watchdog_check_market_open`) and
`routes/simulator.py` (`_markets_currently_open`, `_market_hours_block_check`). The holiday evening-open rule
requires `today.weekday() < 5` ([date_time_utils.py:291](backend/shared/helpers/date_time_utils.py#L291)).
`_ae_segment_flags` (`agent_engine.py`) is the order-path gate; it threads `sessions=`,
`evening_open_on_holidays=` and `special_sessions=` into `is_market_open()`. `_EXCHANGE_TO_SEGMENT` maps
`NCO` to `"commodity"`, so NCO orders now gate on time.
Invariant: every async caller awaits the special-sessions prewarm before the sync open check, and the caches key on `timestamp_indian()`, never `date.today()`.
- **Order-path status (each line is its own status):** ticket (`_ticket_gate_market_hours_and_align_price()`,
  `routes/orders_place.py`), basket (`routes/orders_basket.py`), chase (`_chase_order_impl()`, `algo/chase.py`)
  and `market_lifecycle.py` `poll()` are **closed**. The lifecycle site awaits `fetch_special_sessions_async(segment["exchange"])`
  directly, because the shared helper resolves through `holiday_exchange`. `run_cycle` and `actions.py`
  `_exchange_gate_passes()` ([actions.py:135](backend/api/algo/actions.py#L135)) read the already-built context
  and do not fetch. Template-attach gates went with the **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11)**.
- **Residual sweep, closed:** `_dry_run_context` (`routes/agents.py`), `_movers_prewarm_special_sessions()`
  (`routes/watchlist.py`), `_qt_prewarm_special_sessions()` (`routes/quote.py`) and `_sim_prewarm_special_sessions()`
  (`routes/simulator.py`) each await their own prewarm before a sync gate. The gates keep their sync signatures.
  `warm_special_sessions_cache()` at startup and after each daily refresh is the backstop.
- **Hardening:** `_fetch_mcx_evening_closed_dates()` (`broker_apis.py`) returns `None` on any failure and the
  upsert runs only on a non-`None` result. `_upsert_mcx_evening_closed_sessions_coro()` skips its reconciliation
  DELETE when the weekday-filtered set (`non_weekend`) is empty but auto-rows exist. Holiday caches key on
  `timestamp_indian()`. Prewarm and cache failures log at WARNING and are never cached, so each poll retries.
  `_ae_segment_flags()` honours special-session overrides (dormant: no live reader of those keys).
  Both `fetch_special_sessions` caches store only successful queries, even an empty result.
- **Known limitation:** same-day edits to `market_special_sessions` apply only after a restart or the 05:30 refresh.
  `exchange_clock`'s DB-schedule open/closed signal (which drives EOD scheduling) is still unreconciled.
- **Dry-run:** `any_market_open=bool(base.get("nse_open")) or bool(base.get("mcx_open"))` in `_dry_run_context()`
  ([routes/agents.py](backend/api/routes/agents.py)). It previously read a `segments` key that `_build_context()` never emits.
Full incident history: CLAUDE_HISTORY.md.

**Simulator market-hours guard (default `false` since 2026-10-31)** — `_market_hours_block_check()`
([`routes/simulator.py:187`](backend/api/routes/simulator.py#L187)) refuses a sim start (HTTP 409) only when
`simulator.block_during_market_hours` is explicitly enabled on `/admin/settings`. Both read sites
([`routes/simulator.py:220`](backend/api/routes/simulator.py#L220), [`:806`](backend/api/routes/simulator.py#L806))
fall back to `false`, and `_markets_currently_open()` ([`:240`](backend/api/routes/simulator.py#L240)) still masks
exceptions as `False`. Pointers: [`simulator.py:209`](backend/api/routes/simulator.py#L209); migration `_flip_sim_block_default_once()`.
Invariant: the sim start gate never blocks by default; the sim engine's own clock, not real exchange hours, is authoritative.
Full incident history: CLAUDE_HISTORY.md.

**Abandoned `mode='sim'` orders get a terminal status when a sim run stops (2026-10-31)** —
`_sd_finalize_stale_open_orders()` ([`sim/driver.py:1230`](backend/api/algo/sim/driver.py#L1230)) cancels each
still-open paper order with cancel source `sim_stop` before the stop is recorded (`paper.py` `_CANCEL_SOURCE_LABELS`).
Invariant: stopping a sim run — explicitly, or via a mode-pill switch — never leaves a `mode='sim'`
order dangling at `OPEN`.

**Probe cost — monitor after deploy.** Sites that previously omitted `exchange=` (the simulator
guard and status, the ticker watchdog) can now trigger live Kite-quote probes. `is_trading_day()`
probes only when the calendar says closed (weekend or holiday), the clock is inside 09:00–23:30, and
an exchange is passed ([`date_time_utils.py:140-186`](backend/shared/helpers/date_time_utils.py#L140)).
Roughly once a minute per exchange, cached. If this becomes measurable, add a `probe=False`
passthrough to `_segment_is_open()`. **Not implemented.**

**MCX evening-closed holidays (2026-10-20)** — The NSE holiday-master `COM` entries marked "Closed" for
`evening_session` become zero-width `market_special_sessions` rows (`exchange='MCX'`, `source='nse_auto'`), read as
closed all day. `_fetch_mcx_evening_closed_dates()` ([broker_apis.py:3558](backend/brokers/broker_apis.py#L3558))
returns `None` on any fetch or parse failure, distinct from an empty result. `_upsert_mcx_evening_closed_sessions_coro()`
([broker_apis.py:3633](backend/brokers/broker_apis.py#L3633)) reconciles auto-rows only; operator rows (`source` NULL or
`"manual"`) are never touched. Called from `_task_holiday_refresh()` only on a non-`None` result. Migration
`_migrate_market_special_sessions_source()` ([database.py:842](backend/api/database.py#L842)); model comment in `backend/api/models.py` (`MarketSpecialSession`, near L2406). `_fetch_nse_holiday_master_json()` ([broker_apis.py:3490](backend/brokers/broker_apis.py#L3490)) memoizes a successful response for 5s; failures are never memoized.
Invariant: a failed or malformed NSE fetch never deletes existing closed-evening rows.
Open: a COM-listed date is treated as a full MCX holiday, so a morning trade on such a date is closed too; unverified whether the feed ever lists a morning "Open" on such a date.
Full incident history: CLAUDE_HISTORY.md.

**Conn-service tick forwarder — nightly stop/restart fixed (2026-10-19, commit 7bf11fac)** — In conn-service
mode the local `MmapTickReader` forwarder was stopped at 23:31 and never revived, so LTP froze while Chg% moved.
The stop and unsub paths are now no-ops in this mode; the 08:00 restart calls `check_and_heal()`
([`mmap_ticker.py:160`](backend/brokers/mmap_ticker.py#L160)), which restarts a dead or done poll task and logs
`[MMAP-WATCHDOG]`. `start()` and `ensure_started()` ([`mmap_ticker.py:133`](backend/brokers/mmap_ticker.py#L133), [`:156`](backend/brokers/mmap_ticker.py#L156)) restart a done-but-non-None task. The 23:31 `_snapshot_stop_ticker()` ([`background.py:2972`](backend/api/background.py#L2972)) and 08:00 `_snapshot_restart_ticker()` ([`background.py:3002`](backend/api/background.py#L3002)) are the callers. The three `hasattr()` sites branch on `is_cutover_on()` ([`client/__init__.py:32`](backend/brokers/client/__init__.py#L32)),
and `_task_ticker_watchdog` ([`background.py:5698`](backend/api/background.py#L5698)) calls `check_and_heal()` every 30s.
Freshness keys off `lastLiveTickAt` ([`quoteStream.js:54`](frontend/src/lib/data/quoteStream.js#L54)); the amber
`TICKS STALE` badge is driven by `tickStaleness.svelte.js` ([line 52](frontend/src/lib/data/tickStaleness.svelte.js#L52)) and
[`RefreshButton.svelte:485`](frontend/src/lib/RefreshButton.svelte#L485).
Invariant: a local forwarder stopped by a scheduled job must have a restart path that calls a method which actually exists, and any freshness indicator must key off delivered ticks, never poll activity.
Full incident history: CLAUDE_HISTORY.md.

**Closed-window broker calls gated; nightly WebSocket cycle in conn_service (2026-10-28)** — Closed-window
loops (`_task_order_poll` [order_poll.py:278](backend/api/algo/order_poll.py#L278), `_task_trail_stop`
[background.py:5909](backend/api/background.py#L5909), `_task_oco_pair_watcher` [background.py:6446](backend/api/background.py#L6446),
`_task_funds_offhours` [background.py:8046](backend/api/background.py#L8046)) skip broker calls via a cached clock-plus-calendar check.
`is_any_segment_open_cached()` ([background.py:418](backend/api/background.py#L418)) reads `_MARKET_STATUS_CACHE` ([:207](backend/api/background.py#L207)),
resolved once per IST day by `_resolve_market_status_today()` ([background.py:311](backend/api/background.py#L311)) from `_hr_run_once()`
([:5196](backend/api/background.py#L5196)); the per-segment variant is `is_segment_open_cached()` ([:369](backend/api/background.py#L369)).
Call sites: `_task_trail_stop` ([:5956](backend/api/background.py#L5956)), `_task_oco_pair_watcher` ([:6510](backend/api/background.py#L6510)),
`_task_order_poll` ([order_poll.py:314](backend/api/algo/order_poll.py#L314)). Funds freeze at the last pre-23:31 value.
`_snapshot_stop_ticker()` ([background.py:3315](backend/api/background.py#L3315)) marks idle at 23:31 in a `finally` ([:3363](backend/api/background.py#L3363)).
Conn_service's upstream KiteTicker disconnects at MCX close+1 min and reconnects at the next open (default 08:00), both read from
`exchange_schedule` via `resolve_mcx_gate_bounds(today)` ([calendar_gate.py:167](backend/brokers/service/calendar_gate.py#L167)),
read by `_read_exchange_schedule_rows_async()` ([broker_apis.py:3237](backend/brokers/broker_apis.py#L3237)). Fallback is the
byte-identical 08:00 / 23:30 bounds and is never cached. `ticker_quiet_window_now()` ([calendar_gate.py:257](backend/brokers/service/calendar_gate.py#L257)),
`_ticker_quiet_window_now()` ([service/app.py:794](backend/brokers/service/app.py#L794)), `_task_daily_ticker_cycle()` ([service/app.py:964](backend/brokers/service/app.py#L964)),
`_restart_ticker_for_new_day()` ([service/app.py:872](backend/brokers/service/app.py#L872)), `_ticker_watchdog` phase 1 ([service/app.py:565](backend/brokers/service/app.py#L565))
and the boot connect ([service/app.py:262](backend/brokers/service/app.py#L262)) gate on the quiet window. The nightly cycle uses
`TickerManager.disconnect_keep_reactor()` ([kite_ticker.py:758](backend/brokers/kite_ticker.py#L758)) and `restart()` ([kite_ticker.py:832](backend/brokers/kite_ticker.py#L832)).
Invariant: a closed-window broker call is skipped by a cached clock-plus-calendar check that fails open. A scheduled nightly action never calls `reactor.stop()`. The quiet window is computed from the clock plus the DB calendar (`exchange_schedule`), never stored and never hardcoded.
Tests: `backend/tests/broker/test_ticker_daily_cycle_restart_resiliency.py` (`test_non_zero_width_mcx_override_shifts_the_window`, `test_db_error_falls_back_to_default_never_earlier`).
Full incident history: CLAUDE_HISTORY.md.

**Expiry-day position freeze — snapshots persist until next market open (2026-09)** — Once a F&O
contract's own expiry passes, its final `daily_book` snapshot is served unchanged until 08:00 IST next
trading day; `daily_book` is the only data in the closed window, so frozen rows are never deleted early.
Classifier `expiry_status()` ([`backend/api/algo/expiry_freeze.py`](backend/api/algo/expiry_freeze.py)) returns
`not_expiry` / `frozen` / `refresh_eligible`. Closed-early positions use the 7-day orphan sweep unchanged.
Pipeline: the orphan sweep (`_delete_orphan_positions()`, `_delete_prior_orphan_positions()`) skips `frozen` rows;
`kind='positions_empty'` is written only on broker-confirmed zero (`_write_confirmed_empty_marker()`);
`_union_and_filter_expiry_frozen_rows()` stops a fresh batch masking frozen rows; `refresh_eligible` rows are excluded.
Derivatives: `derivativesMath.js:annotateOptionCandidates()` falls back to `decomposeSymbol()` for purged contracts
(sibling of `pageLoad.js:buildCandidatePositions()`). Live fetch: `is_live_row_past_freeze_window()`
([expiry_freeze.py](backend/api/algo/expiry_freeze.py)) is applied by `_filter_expired_live_rows()` in
`positions.py:_fetch()` before enrichment; `background.py:_preload_db_lkg_cache()` is hardened to match.
Invariant: both DB-snapshot and live-fetch paths now check expiry status; no path can leak an expired contract with stale pricing into live account totals.
Open: `expiry_if_closed_on_own_expiry_day()` still uses the last-Thursday MCX approximation; the live path reads the real expiry via `_mcx_future_real_expiry()`.
Full incident history: CLAUDE_HISTORY.md.

**WebSocket subscription** — `MODE_LTP`, event-driven push. All brokers (Kite, Dhan, Groww) use the **same KiteTicker WebSocket** — there is no Dhan or Groww WebSocket. LTP for Dhan/Groww positions is delivered via KiteTicker after the instrument token is resolved from (tradingsymbol, exchange). **Critical: always use `subscribe_with_sym([(token, symbol)])` to subscribe**, not bare `subscribe([token])`** — bare subscriptions never populate the ticker's `_token_to_sym`/`_sym_to_token` mapping, causing every tick to publish with `sym=""` and be silently dropped by symbol-keyed frontend consumers until the next 5-min background cycle rediscovers the instrument. New instrument from order fill: use `_subscribe_filled_pairs()` helper (`backend/api/routes/orders.py`) to resolve (symbol, exchange) to instrument token and subscribe immediately — this canonical path now covers Kite/Dhan/Groww postbacks, admin reconcile sweep, open-order watchdog, and chase's terminal-fill detection. Full design: memory `project_websocket_design`.

**Dhan/Groww order detection** — Fill detection relies on broker webhooks + periodic book poll. Kite webhooks are reliable. Dhan webhook (`/dhan_postback`) must be manually configured in the Dhan partner dashboard — if not configured, fills are detected only at the next 5-min `_task_performance` poll. Groww webhook support is uncertain (Groww may not send postbacks). Verify Dhan webhook URL is set to `https://ramboq.com/api/orders/dhan_postback` in Dhan's partner portal before relying on immediate fill detection. The 5-min book poll is the guaranteed backstop for all brokers.

**Postback authentication (2026-09)** — `/dhan_postback` and `/groww_postback` (`backend/api/routes/orders.py`) verify a shared-secret `?token=` via `_pb_verify_shared_token()` (secrets `dhan_postback_token` / `groww_postback_token`). Dhan and Groww do not sign payloads; Kite's HMAC check is `orders_postback.py:_pb_verify_signature`. The broker partner dashboards must carry `?token=<secret>` on each webhook URL. `_pb_fallback_lookup_row` narrows the account-less Groww fallback to accounts on the same broker via `_broker_id_for()`.
Invariant: a missing postback secret fails open and logs one CRITICAL per broker per process start, so the gap is never silent.

**Position-refresh immediacy (2026-09)** — Post-fill position polls (`_positions_refresh_after_fill`, `orders.py`) pass `force_refresh=True` on every attempt, since the 30s-TTL cache otherwise re-serves the stale read. The ticket-success path (`_opp_live_handle_success`, `orders_place.py`) also schedules that poll, scoped to Dhan and Groww via `_broker_id_for()`; Kite is excluded because its own postback already triggers it promptly.
Full incident history: CLAUDE_HISTORY.md.

**Account pre-selector freeze — reactive stale-read in order modal (2026-09-28, commit ed3938db)** — The order modal's account
pre-selector (`PageHeaderActions.svelte:_effectiveAccount`) read `localStorage` through a non-reactive `resolveAccount()` ([frontend/src/lib/data/accounts.js](frontend/src/lib/data/accounts.js))
inside `$derived`, so it froze at its first value. It now reads the reactive `recentAccountStore` / `defaultAccountStore`.
Invariant: never call a function that reads `localStorage`/a non-store singleton from inside `$derived`/`$effect` — bridge through a real Svelte store (or `$state`) so the dependency is tracked.
Full incident history: CLAUDE_HISTORY.md.

**REMOVED — Order Ticket Bracket/template re-wire (2026-10-16)** — Ticket-tab template binding, removed with the Bracket/Template/GTT system. Generalizable: an effect inside a component kept mounted-but-hidden must gate on its visibility flag before it writes any shared or bound state. Full history: CLAUDE_HISTORY.md.

**Basket leg tagged to a stale account after switching accounts mid-build (2026-11-18, commit `c5dac304`)** —
A hidden `OrderTicket` kept a one-shot `_account` mirror, so new basket legs carried the pre-switch account. A
continuous re-sync effect ([OrderTicket.svelte:1562-1566](frontend/src/lib/order/OrderTicket.svelte#L1562)) fixes it, and the account
echo effect ([:1574](frontend/src/lib/order/OrderTicket.svelte#L1574)) returns early on `suspended`. `_mergeIntoBasket`
([OptionChainTab.svelte:594](frontend/src/lib/order/OptionChainTab.svelte#L594)) and `_netAgainstBasket`
([:618](frontend/src/lib/order/OptionChainTab.svelte#L618)) now match on `account` as well as `sym` + `side`.
Invariant: an effect inside a mounted-but-hidden component never writes shared account state, and a basket leg is matched and tagged by the account it was staged under.
Full history: CLAUDE_HISTORY.md.

**REMOVED — Bracket default scope on the Ticket tab (2026-11-01)** — The Bracket default-scope resolution and side-flip clearing went with the Bracket/Template/GTT system. Generalizable: when several UI spots derive the same default, they must resolve one shared scope expression, not each their own. Full history: CLAUDE_HISTORY.md.

**REMOVED — Ticket preview template-resolve degrade (2026-11-02)** — The retired Bracket preview's broad-except degrade
(structured 200 instead of a raw 500). Generalizable: a read-only preview degrades rather than raw-500 on a transient resolver failure.
Still live: `InstrumentsCacheMissError(ValueError)` ([base.py:29](backend/brokers/base.py#L29)) is raised only from the `lot_size<=1` branch of `_validate_exchange_qty_multiple` ([base.py:73](backend/brokers/base.py#L73)); sub-lot and non-multiple quantities must never be retried.
Full history: CLAUDE_HISTORY.md.

**REMOVED — retry wrapper around the Ticket preview's template resolve (2026-11-02)** — Built, then removed when it was
found unreachable (the preview short-circuits before any broker call). Generalizable: a retry or recovery mechanism must be verified reachable on the real failure path it claims to protect before it ships.
Still live: `InstrumentsCacheMissError` typing ([base.py:29](backend/brokers/base.py#L29)).
Full history: CLAUDE_HISTORY.md.

**REMOVED — Chain live-wing confirmation badge (2026-11-02)** — A read-only badge on the Chain strike cell for a live Bracket wing.
Generalizable: keep read-only confirmation state out of any pre-submit staging array, so a later Submit cannot re-place a live order.
Full history: CLAUDE_HISTORY.md.

**REMOVED — Chain Bracket scope carry-forward (2026-11-02)** — A Default re-bound and flashed on a Chain scope change, instead of clearing silently.
Generalizable: a scope change must never silently drop an armed default, and a named user pick is never auto-changed.
Full history: CLAUDE_HISTORY.md.

**REMOVED — Bracket status pill on the order card (2026-11-02)** — The Pending / Tmpl Hold / Active pill and its one-click hold release.
Generalizable: derive a status pill from the row's own fields, and let only a real held state trigger a release.
Full history: CLAUDE_HISTORY.md.

**Chase countdown column minimum-width guard on mobile (2026-10-16, commit de68fbda)** — The age/countdown column in `ChaseCard.svelte` had no minimum width (`minmax(0, 0.6fr)`), allowing it to shrink to unreadable slivers on narrow mobile viewports competing with 8+ other columns and a locked-minimum kill button. Fixed by setting `minmax(2.1rem, 0.6fr)` in both `.cc-row` and `.cc-compact .cc-row` grid templates.

**ChaseCard header-drawer column floors on mobile (2026-10-23; commit `bcb9bad6`)** — Every non-compact `.cc-row`
track in `ChaseCard.svelte` has a content-derived floor ([ChaseCard.svelte:729-744](frontend/src/lib/order/ChaseCard.svelte#L729));
when the container is narrower than the floors, the `.cc-grid` scrolls. The compact override ([:754-760](frontend/src/lib/order/ChaseCard.svelte#L754))
keeps its `minmax(0, …)` tracks.
Invariant: a grid track may not squeeze its content past legibility. Overflow scrolls instead.
Full history: CLAUDE_HISTORY.md.

**Chase, Draft and Hedge are disabled, never hidden, while the other is on (2026-11-28)** — While Draft is on, Chase
is greyed and inert, not unmounted, so the layout does not shift. Chain: the CHASE cluster takes `.oes-chase-protected`
([OptionChainTab.svelte:2160](frontend/src/lib/order/OptionChainTab.svelte#L2160)); DRAFT is `disabled={hedgeOn}`
([:1524-1530](frontend/src/lib/order/OptionChainTab.svelte#L1524)); HEDGE is `disabled={draftMode || _hedgeUnsupportedBfo}`
([:1557-1563](frontend/src/lib/order/OptionChainTab.svelte#L1557)); turning Draft on clears `hedgeOn` ([:159-161](frontend/src/lib/order/OptionChainTab.svelte#L159)).
Ticket: CHASE is gated on order type only (`_chaseEnabled`, [SymbolPanel.svelte:1390](frontend/src/lib/SymbolPanel.svelte#L1390));
Draft ON adds `.oes-chase-protected` ([SymbolPanel.svelte:2522](frontend/src/lib/SymbolPanel.svelte#L2522), CSS [:4449](frontend/src/lib/SymbolPanel.svelte#L4449)).
The CHASE cluster is always rendered ([OptionChainTab.svelte:1481](frontend/src/lib/order/OptionChainTab.svelte#L1481)); HEDGE also disables for SENSEX/BANKEX ([OptionChainTab.svelte:251](frontend/src/lib/order/OptionChainTab.svelte#L251)); the DRAFT toggle renders at [SymbolPanel.svelte:2578-2586](frontend/src/lib/SymbolPanel.svelte#L2578) and the shared submit tooltip at [SymbolPanel.svelte:3092](frontend/src/lib/SymbolPanel.svelte#L3092).
Hedge is Chain-only.
Invariant: while Draft is on, Chase is displayed inert and never unmounted. Draft and Hedge are never both on, and neither control is hidden by the other, only disabled.
Full history: CLAUDE_HISTORY.md.

**Order-ticket current quantity — `heldQtyFor` / `_effCurrentQty` (2026-11; commit `d2f3eb5e9`)** —
- `heldQtyFor(sym, account, positionRows)` ([spreadGate.js:308](frontend/src/lib/data/spreadGate.js#L308))
  returns the signed held quantity for one symbol and account, summed across product rows. It is the
  same cross-product sum `isCloseIntentLeg` uses. It is correct for open/close classification, not for
  execution-time product resolution.
- `OrderTicket.svelte` derives `_liveHeldQty` from `portfolioStore.positions.rows` ([:1933-1938](frontend/src/lib/order/OrderTicket.svelte#L1933)).
  `_effCurrentQty` ([:1952-1955](frontend/src/lib/order/OrderTicket.svelte#L1952)) is the single source every
  open/close and margin-chip read in the file uses. It trusts the host's `currentQty` prop only when that is
  non-zero and the ticket has not resolved to a different contract from the host's `symbol`. Otherwise it
  uses the live lookup.
- **Known gap, open.** `_liveHeldQty` returns 0 for equity ([:1934](frontend/src/lib/order/OrderTicket.svelte#L1934)),
  because a same-day holdings sale appears as a negative CNC position row. So the equity `cash_released` branch
  of `marginChipMode` ([orderTicketSubmit.js:89-101](frontend/src/lib/order/orderTicketSubmit.js#L89)) fires only
  when the host passes `currentQty` explicitly. Per the 2026-11-28 audit, a ticket opened from the watchlist never
  gets it for equity. Needs an operator decision on whether equity held quantity should also resolve from the
  position row.

**`resolveChipCashFlowKind` — the one margin-chip classifier (2026-11; commit `381b5dcf0`)** —
`resolveChipCashFlowKind(meta, { currentQty, orderQty })` ([orderTicketSubmit.js:145-159](frontend/src/lib/order/orderTicketSubmit.js#L145))
is the canonical resolver for the margin chip's `cashFlowKind`. It returns the meta's own value when set.
Otherwise it delegates to `marginChipMode()` ([:152](frontend/src/lib/order/orderTicketSubmit.js#L152)), replacing an
earlier duplicate classification that could diverge from it. `SymbolPanel.svelte` calls it at
[:1188](frontend/src/lib/SymbolPanel.svelte#L1188) and [:1210](frontend/src/lib/SymbolPanel.svelte#L1210). Do not add a
second classifier.

**`resolveHedgeParentChange` — the hedge leg follows its parent's lots 1:1 (2026-11-28)** —
`resolveHedgeParentChange(sig, parent)` ([spreadGate.js:263-282](frontend/src/lib/data/spreadGate.js#L263)) returns
keep, resize or remove. A parent lots change returns `resize`, which sets the hedge's lots to the parent's new lots.
A symbol, side or account change removes the hedge. `OptionChainTab` applies it in an effect
([:977-1013](frontend/src/lib/order/OptionChainTab.svelte#L977), decision at [:985](frontend/src/lib/order/OptionChainTab.svelte#L985)).
- **Known behaviour, flagged.** A manual stepper edit to the hedge leg's own lots is overwritten the next time the
  parent's lots change. This is documented but not yet approved by the operator as the intended tradeoff.

**MCX agri close time — UNVERIFIED, and a known DTE inconsistency with the backend (2026-11-28; commit `6bd728b84`)** —
- `MCX_AGRI_CLOSE_TIME = { hour: 17, minute: 0 }` ([mcxCloseTime.js:169](frontend/src/lib/data/mcxCloseTime.js#L169))
  is applied by `resolveExpiryCloseDateTime(expiryIso, isMcx, isAgri)` ([:195-205](frontend/src/lib/data/mcxCloseTime.js#L195))
  for COTTON, MENTHAOIL and CPO (`MCX_AGRI_COMMODITIES`, [resolveUnderlying.js:313](frontend/src/lib/data/resolveUnderlying.js#L313)).
  The Chain tab's DTE chip passes `isAgri` ([OptionChainTab.svelte:392-393](frontend/src/lib/order/OptionChainTab.svelte#L392)).
- **UNVERIFIED.** The 17:00 value is not confirmed against an authoritative MCX circular. The code comment says so
  ([mcxCloseTime.js:158-167](frontend/src/lib/data/mcxCloseTime.js#L158)).
- **Known, unresolved inconsistency.** The backend has no agri branch. `_MCX_COMMODITIES` includes the agri roots
  ([derivatives.py:567-569](backend/api/algo/derivatives.py#L567)). `_close_time_for_row` routes every MCX row through
  `close_time_for_exchange("MCX", expiry)` ([derivatives.py:1087-1089](backend/api/algo/derivatives.py#L1087)), which
  returns the standard DST-aware non-agri close (23:30 or 23:55) and has no agri branch. So for COTTON, CPO and
  MENTHAOIL the Chain tab's DTE chip (17:00) and the backend Greeks/payoff DTE (23:30 or 23:55) can disagree.
  Needs an operator decision: confirm the agri close, then mirror it in the backend or document the difference.

**`marketOpenStore` — one shared market-open poll (2026-11)** —
- `marketOpenStore` ([stores.js:1438-1444](frontend/src/lib/stores.js#L1438)) is one `readable` backed by
  `createMarketOpenPoll()` ([marketHours.js:316](frontend/src/lib/marketHours.js#L316)). It replaces four independent
  30s pollers, each calling `isNseOpen()`/`isMcxOpen()` and caching locally: `RefreshButton.svelte` ([:121](frontend/src/lib/RefreshButton.svelte#L121)),
  `PositionStrip.svelte` ([:360](frontend/src/lib/PositionStrip.svelte#L360)), `OrderTicket.svelte` ([:2584](frontend/src/lib/order/OrderTicket.svelte#L2584))
  and `SymbolPanel.svelte`'s Chain-tab resolution ([:2138](frontend/src/lib/SymbolPanel.svelte#L2138)).
- It is wired through `visibleInterval` ([stores.js:1434-1436](frontend/src/lib/stores.js#L1434)), not a bare
  `setInterval`. Per the `stores.js` comment, that keeps pause-while-hidden, immediate refire on return and the
  hibernation subscriber. `visibleInterval` returns a teardown function, which `clearIntervalFn` invokes.
- Consolidation test: `frontend/src/lib/__tests__/marketOpenStoreConsolidation.test.js`.

**`baselineGapDayPnlSubstitute` — OPEN RISK, needs an operator decision (2026-11-28)** —
- `baselineGapDayPnlSubstitute(p)` ([nav.js:119-121](frontend/src/lib/data/nav.js#L119)) returns the row's own
  lifetime `pnl` for a `baseline_stale` row. `baseDayPnlForPosition` returns it ([:160](frontend/src/lib/data/nav.js#L160)),
  so every aggregate built on it inherits the value. The backend mirror is `pnl_math.baseline_gap_day_pnl_substitute`.
  A hard 0 was rejected earlier, because it hid a real loss from `loss-positions-total`.
- **OPEN RISK — flagged, not approved.** The substitute shows a full LIFETIME P&L figure as Day P&L. It is only a fair
  proxy for today's move when prior-day gains are small. Per the 2026-11-28 audit, most display surfaces (NavStrip,
  derivatives Legs grid, PerformancePage, TOTAL rows) show this figure with no staleness marker. Only the MarketPulse
  Day P&L column renders "—" for `baseline_stale` rows ([pulseColumns.js:718](frontend/src/lib/data/pulseColumns.js#L718)).
- Needs an operator decision: keep lifetime P&L as the displayed Day P&L with a marker on every surface, render "—"
  as MarketPulse does, or choose another tradeoff. Do not treat the current behaviour as settled.

**CSS colour tokens — row stripe and amber alphas, consolidated (2026-11; commit `7e61fe64d`)** —
- `--grid-row-alt-bg` ([app.css:647](frontend/src/app.css#L647)) is the single canonical row-stripe token.
  `--row-tint-odd-bg` ([:656](frontend/src/app.css#L656)) and the ag-Grid `--ag-odd-row-background-color`
  ([:1643](frontend/src/app.css#L1643)) alias it. `--grid-row-alt-bg-strong` ([:655](frontend/src/app.css#L655)) is a
  deliberate α0.55 variant for pills, not drift.
- `--algo-amber-18`, `-22` and `-55` ([app.css:88-90](frontend/src/app.css#L88)) are pure aliases of existing amber
  tokens, so they resolve to the exact prior literal values. `--algo-amber-70`, `-85` and `-90` ([:91-93](frontend/src/app.css#L91))
  are new names for alphas that previously had no token. The 2026-11-28 audit reports no visible colour change.
- Use these tokens. Do not reintroduce the literal rgba values.

**Chain ITM wash spans the strike column; basket-leg pill contrast (2026-10-23; commit `a0e2e3e0`)**
— Cosmetic. The ITM call and put background wash stopped at the CE/PE cell boundary. It now extends
into the shared strike column: ITM calls spread right toward centre, ITM puts spread left toward
centre. The Chain-tab basket-leg pill in `SymbolPanel.svelte` moves from the faint rest-state alpha
(-14) to the existing -22 emphasis tier. No new colour is introduced.

**Chain ITM wash hue swapped — CE orange, PE green (2026-10-25, commit `14e64d68`)** — A deliberate operator reversal of the
2026-09-30 header-aligned wash: ITM calls wash `--algo-orange`, ITM puts wash `--algo-green`
(`.chain-row-itm-call .chain-td-ce`, `.chain-row-itm-put .chain-td-pe`, [OptionChainTab.svelte](frontend/src/lib/order/OptionChainTab.svelte)).
The ATM row marker is an inset `box-shadow`, not a border, and `.chain-row-active.chain-row-atm` carries both edges.
Do not revert the hue without a new explicit operator instruction.
Full history: CLAUDE_HISTORY.md.

**Mobile page header never wraps; footer top-aligns; status pills stay whole (2026-10-23)** — On the algo shell
([`+layout.svelte`](<frontend/src/routes/(algo)/+layout.svelte>)), `.page-header` is `flex-wrap: nowrap` ([+layout.svelte:2315](<frontend/src/routes/(algo)/+layout.svelte#L2315>))
so only `.ats-root` shrinks and scrolls; `.algo-footer` is `align-items: flex-start` at ≤640px ([+layout.svelte:2461](<frontend/src/routes/(algo)/+layout.svelte#L2461>));
`OrderCard`'s `.algo-status-pill` is `flex-shrink-0` ([OrderCard.svelte:229](frontend/src/lib/order/OrderCard.svelte#L229));
the status-chip row scrolls ([OrderBook.svelte:1104-1114](frontend/src/lib/OrderBook.svelte#L1104)).
Invariant: header overflow is absorbed by a shrinking child (AlgoTimestamp's scroll), never by wrapping the row. Button groups are always pinned and visible.
Full history: CLAUDE_HISTORY.md.

**Order Ticket Chase/Draft click-to-pin tooltips (2026-10-16, commit bd2f0946)** — "(i)" InfoHint chips beside the CHASE and DRAFT labels in `SymbolPanel.svelte` and `OrderTicket.svelte`, kept separate from their toggles so help clicks never flip order behaviour. The CHASE tooltip shows per-tier wait times from `backend/api/routes/orders_helpers.py:_live_chase_config`. Test: `frontend/e2e/order_ticket_chase_bracket_draft_tooltips.spec.js`.
- The BRACKET tooltip went with the **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11)**; history only.

**Order pill never showed or updated its limit price (2026-11-18, commit `db3756af`)** — A resting order's `average_price: 0` read as a fill, so the pill showed "0.00" instead of the live limit. Only a value `> 0` counts as a fill in `OrderCard.svelte` `_filled` ([:123](frontend/src/lib/order/OrderCard.svelte#L123)) and `_slippage()` ([:139](frontend/src/lib/order/OrderCard.svelte#L139)).
Invariant: a zero or missing average price is never a fill price. An OPEN order displays its live limit.
Full history: CLAUDE_HISTORY.md.

**Order price tick-rounding (2026-09-28, commit 4c61e47f)** — Tick-snapped prices carried IEEE 754 residue and Kite rejected them. `OrderTicket.svelte:_roundToTick` and `backend/api/routes/orders_helpers.py:_align_price_to_tick` now re-round the result to the tick's own precision: `Number(result.toFixed(decimalPlaces))`.
Invariant: tick-snap results are always rounded to the tick's own precision before transmission to broker.
Full history: CLAUDE_HISTORY.md.

**Order-lifecycle races — final-status guards and locking (2026-09-28, commit 97ed1c8c)** — Status writers refuse to
overwrite `ALGO_ORDER_FINAL_STATUSES` (`{FILLED, REJECTED}`, [backend/api/models.py](backend/api/models.py)); CANCELLED, CANCEL_FAILED and UNFILLED stay writable because a resting broker order may still fill. Mutation paths lock the row with `.with_for_update()` (`orders_postback.py:_pb_event_kite`, `orders_postback.py:_sync_algo_order_rows`, `chase.py:_chase_terminal_update_db`, `orders.py:list_active_chases`). Every path into FILLED calls `_pb_write_ledger_fills`. Take-profit arming checks for its child under the lock and threads `filled_qty` and `parent_product` explicitly; chase applies the Kite postback's offsetting-position guard.
Invariant: admin reconcile (`orders.py:list_active_chases`) is exempt from the final-status guard, because it is the repair path that corrects stuck rows from broker truth.
Full history: CLAUDE_HISTORY.md.

**Cancel paths must call chase's `mark_killed()` (2026-10-15, commit ecc829c8)** — Chase re-places any order it does not see marked killed. Every operator cancel path (admin `cancel_order` route, agent `_action_live_cancel_order`, `_al_cancel_broker_orders`) calls `mark_killed(order_id)` BEFORE the broker cancel. The Kill route marks the algo-order id first, via `mark_order_killed()` ([chase.py:687](backend/api/algo/chase.py#L687)), so the marker survives a broker-id swap (`kill_chase`, [orders.py:1988](backend/api/routes/orders.py#L1988)). `POST /api/orders/cancel-all` reuses `cancel_all_orders_scoped()`.
Invariant: any operator-initiated cancel — UI, agent DO-action, or CLI — must call `mark_killed()` so chase never re-places a genuinely cancelled order.
Full history: CLAUDE_HISTORY.md.

**Chase live attempts, broker cancel throttling, superseded-row dedup, header chase popup (2026-10-23)** — `AlgoOrder.attempts` is written on every cancel-and-replace sync ([chase.py:1137](backend/api/algo/chase.py#L1137), [:1166-1167](backend/api/algo/chase.py#L1166)). Kite and Groww `cancel_order` are rate-limited ([kite.py:504](backend/brokers/adapters/kite.py#L504), [groww.py:1411](backend/brokers/adapters/groww.py#L1411)). `OrderBook.svelte` suppresses a superseded broker id for 25 s ([OrderBook.svelte:92-104](frontend/src/lib/OrderBook.svelte#L92), [:255-267](frontend/src/lib/OrderBook.svelte#L255)). The header chase popup mounts a non-compact `<ChaseCard>` ([+layout.svelte:1611](<frontend/src/routes/(algo)/+layout.svelte#L1611>)).
Invariant: a chase's `attempts` reflects the in-flight cancel-and-replace, and a superseded broker order must never render as an independent open order while its own cancel is pending. Any operator cancel path must also call `mark_killed()` (see the entry above).
Full history: CLAUDE_HISTORY.md.

**Chase robustness round 2 — fail-closed finalization, stuck/timeout detection, header drawer, ChaseCard remount-loop fix (2026-10-23)** —
An unknown-fate abort writes `CANCEL_FAILED`, never `REJECTED` ([ALGO_ORDER_FINAL_STATUSES](backend/api/models.py), see Order-lifecycle races). `_run()` ([chase.py](backend/api/algo/chase.py)) caps each broker call at 30 s; a `_place_order` timeout takes a non-retrying ambiguous-abort path, and a wall-clock stuck detector aborts and alerts. `get_broker_order_truth()` / `apply_order_truth()` ([orders_helpers.py:730](backend/api/routes/orders_helpers.py#L730), [:762](backend/api/routes/orders_helpers.py#L762)) are the one broker-truth accessor. `superseded_broker_order_ids_json` is written before the replacement is placed ([chase.py:886](backend/api/algo/chase.py#L886)). The countdown gates on `OPEN` only. ntfy is a binary action-required gate decided at dispatch. The header chase drawer opens the non-compact ChaseCard, and `/orders` runs one always-mounted instance, with a `_loadedOnce` guard against the remount loop.
Invariant: a chase never finalizes an order whose broker fate it cannot confirm. A bound value written by several component instances must be written only once its writer holds real data.
Full history: CLAUDE_HISTORY.md.

**Chase Kill lifecycle — algo-order-keyed kill, re-killable CANCEL_FAILED, truthful `ok` (2026-10-23)** — `kill_chase` ([orders.py:1988](backend/api/routes/orders.py#L1988)) marks the algo order first, retries a dispatch race via `_rco_kill_resolve_dispatch_race` ([orders.py:1577](backend/api/routes/orders.py#L1577)), and returns `pending: true` while still ambiguous. `ok` is the real outcome (`test_kill_chase_paper.py`). A `CANCEL_FAILED` row is re-killable after a broker-truth check. `ChaseCard.svelte` `_kill()` treats success as `!!r?.ok && !r?.err`.
Invariant: a Kill response never reports success for an unconfirmed cancel. A Kill never writes a terminal status while a chase still owns the row.
Deploy coupling: `fa70a893` requires `6ba6936e`; `d53ad4c9` pairs with `fa70a893`. Ship together.
Full history: CLAUDE_HISTORY.md.

**REMOVED — Retry-attach per-row lock across placement and persist (2026-11-01)** — The retry path's attach was a
Bracket/Template/GTT operation, removed with that system. Generalizable: when two triggers can act on the same row, hold one lock across both the placement and the persist of the record that makes the action idempotent, so no concurrent trigger can act in between. Full history: CLAUDE_HISTORY.md.

**Order reconcile consolidated onto one accessor; periodic order-poll sweep; postback follow-up (2026-10-23)** —
`list_active_chases`, the admin reconcile routes (`backend/api/routes/orders.py`) and the open-order watchdog all use `get_broker_order_truth()` / `apply_order_truth()`. `reconcile_row_and_followup()` ([order_poll.py:66](backend/api/algo/order_poll.py#L66)) adds the side effects on a genuine FILLED correction (ws-resubscribe via `_subscribe_filled_pairs`, an urgent `order_correction` alert) — its own docstring still claims a "template attach" side effect too, but that call was removed with the Bracket/Template/GTT system (T3.1, 2026-11) and never replaced; the docstring is stale, the code is not. It is a no-op while `is_chase_active()` ([chase.py:722](backend/api/algo/chase.py#L722)); only chase's own check passes `owning_chase=True` ([`_ch_periodic_broker_truth_check`, chase.py:3046](backend/api/algo/chase.py#L3046)), and the backstop `_ch_backstop_reconcile_one` ([chase.py:824](backend/api/algo/chase.py#L824)) runs after the marker clears. `_task_order_poll()` ([order_poll.py:258](backend/api/algo/order_poll.py#L258)) sweeps every live OPEN / CANCEL_FAILED order every 5 min. `_pb_followup_verify` runs 5 s after each terminal postback ([orders_postback.py:940](backend/api/routes/orders_postback.py#L940)). Admin bulk `missing` now means "broker response unavailable", and per-card reconcile returns `truth.available=False` instead of HTTP 502. `recover_live_chases()` re-verifies each order with a targeted lookup before resuming it.
Invariant: a reconcile never resolves an order to `UNFILLED` on a missing or empty broker response.
Full history: CLAUDE_HISTORY.md.

**Chase correctness — restart safety and circuit-breaker scope (2026-10-23)** — `_recover_query_and_cancel_resting` ([background.py:8012](backend/api/background.py#L8012)) refuses to restart a chase when its cancel cannot be confirmed gone, and `recover_live_chases()` ([background.py:8193](backend/api/background.py#L8193)) skips that restart. A `ChaseConfirmTimeout` ([orders_helpers.py:294](backend/api/routes/orders_helpers.py#L294)) is not a broker rejection and does not count toward the circuit breaker.
Invariant: restart and abort paths never guess broker fate. The circuit breaker counts only real rejections.
Full history: CLAUDE_HISTORY.md.

**Live ticket placement fail-closed on AlgoOrder pre-persist (2026-09-28, commit 8fca413b)** — A failed pre-persist of the `AlgoOrder` row now refuses the order with HTTP 503 (`orders_place.py:ticket_order_handler`) instead of placing it untracked.
Full history: CLAUDE_HISTORY.md.

**OrderBook no longer flickers on transient broker-fetch failure (2026-09-28, commit 298cd38c)** — `OrderBook.svelte` freezes to last-known-good broker state on a failed fetch, never collapsing to stale algo-only rows.
Full history: CLAUDE_HISTORY.md.

**Multi-leg basket submit must not close the SymbolPanel modal mid-placement (2026-10-16)** — `SymbolPanel.svelte:submitBasket()` calls the host's `onSubmit` once per placed leg, so hosts must not close on the first call; `MarketPulse.svelte` shows a toast instead.
Invariant: a `SymbolPanel` host's `onSubmit` must never assume "called once" — basket submits call it N times, and closing on the first call truncates the UI mid-placement even when every leg succeeds.
Full history: CLAUDE_HISTORY.md.

**Qty +/- stepper on a staged basket pill removes the leg at zero (2026-11-18, commit `46353a1d`)** — The generic pill
stepper ([SymbolPanel.svelte:2644-2645](frontend/src/lib/SymbolPanel.svelte#L2644)) calls `removeBasketLeg(i)` ([:2708](frontend/src/lib/SymbolPanel.svelte#L2708)) at zero rather than clamping at 1.
Invariant: a route that reduces a staged leg to zero removes it. No staged leg sits at qty 0 with its minus disabled.
Full history: CLAUDE_HISTORY.md.

**Order-ticket "Market closed" false warning on MCX CE/PE cache miss (2026-10-23, commit `20b3b71a`)** — The root-future rescue in `exchangeOptions` and `_resolvedExchange` ([OrderTicket.svelte](frontend/src/lib/order/OrderTicket.svelte)) now covers CE/PE as well as FUT, so a cache miss no longer resolves to a false "Market closed" warning. The backend segment gate was never affected.
Full history: CLAUDE_HISTORY.md.

**Order submission gated on market depth; chase classifies recoverable vs non-recoverable failures (2026-10)** — Submit stays
disabled until the active strike's own depth has loaded: `OrderTicket.svelte` resets `_lastQuote` on each strike change and derives `_depthPending`, which SymbolPanel's shared Submit mirrors. In chase, `_ch_is_recoverable_error()` ([chase.py](backend/api/algo/chase.py)) aborts only on `BrokerInputError` / `BrokerCapabilityError` / `BrokerAuthError`; other failures retry (cap `_MAX_CHASE_ERRORS = 3`), and rate-limit errors back off `_CH_RATE_LIMIT_BACKOFF_SECONDS = 30`. A broker REJECTED poll is re-checked by `_ch_rejection_is_recoverable()`; a price-shaped reason returns `"rejected_continue"`, handled like `"cancelled_continue"`.
Invariant: margin, RMS, risk and permission rejections are never recoverable, even when the message also mentions price; `_CH_NON_RECOVERABLE_REJECTION_HINTS` is checked first.
Full history: CLAUDE_HISTORY.md.

**Frontend SWR extension — Orders grid, LogPanel tabs and Derivatives strategy/spot survive reload (2026-11-19)** — Stale-while-revalidate for surfaces that blanked on reload, chosen by fetch shape. `ordersStore` ([marketDataStores.svelte.js:639](frontend/src/lib/data/marketDataStores.svelte.js#L639)) is a `createDataStore` singleton whose fetcher throws on a broker-leg failure; its "no data yet" gate is `value == null && !error && !meta.fetchFailed` ([OrderBook.svelte:122](frontend/src/lib/OrderBook.svelte#L122)), not `loading`. LogPanel tabs use `cachedRead`/`cachedWrite` ([persistentCache.js](frontend/src/lib/data/persistentCache.js)) per mode or scope; the mode-switch wipe effect needed a `_hydratedForMode` one-shot guard ([LogPanel.svelte:394](frontend/src/lib/LogPanel.svelte#L394)) so the hydrated mode's first run skips only the stale-rows clear, not its routing branches. The derivatives strategy cache and `underlyingSpotStore` Tier-2 persist per root; hydration runs in `loadUnderlyingSpots()` ([underlyingSpotStore.svelte.js:108](frontend/src/lib/data/underlyingSpotStore.svelte.js#L108)).
Invariant: a store read from inside a `$derived` stays a pure read. Tier-2 hydration, or any other `$state` write, belongs in the effect or onMount that calls it, never inside the read function.
Full history: CLAUDE_HISTORY.md.

**Frontend request-generation guard against out-of-order fetches (2026-09-28, commit aae9fd03)** — `createDataStore` in `frontend/src/lib/data/dataStore.svelte.js` now carries a generation/request-ID on every fetch and discards responses from older generations. A slower older fetch could previously clobber a faster newer one's result, leaving stale data displayed as current. Invariant: response consumer always rejects any payload with gen_id < current_gen_id before applying to store state.

**MCX virtual-root alias no longer flips between calendar-spread legs (2026-09-28)** — `_add_mcx_spot_anchors`'s Pass 2 ([background.py](backend/api/background.py)) aliases the canonical front-month from `list_active_futures(root, limit=1)`, because `_virtual_root_aliases` ([kite_ticker.py](backend/brokers/kite_ticker.py)) is keyed by token and two held legs of one root would otherwise race for the same symbol.
Invariant: any virtual root resolves to exactly one active contract token at any given time, for both options-anchored and pure-futures-only roots.
Full history: CLAUDE_HISTORY.md.

**NAV forced write scoped to genuine gaps (2026-09-28)** — `_run_nav_compute_once` ([background.py:7075](backend/api/background.py#L7075)) pins `target_date` before its slow compute, so a compute that straddles IST midnight still writes the intended date.
Full history: CLAUDE_HISTORY.md.

**Alert-latch hydration bounded to today at SQL level (2026-09-28)** — `_v2_hydrate_latch()` ([agent_engine.py:2170](backend/api/algo/agent_engine.py#L2170)) applies the today bound in SQL, so a restart reads one day's `agent_events`, not the full table.
Full history: CLAUDE_HISTORY.md.

**Position state badge system (2026-10-16)** — `positionStateBadge(row)` ([positionStateBadge.js](frontend/src/lib/data/positionStateBadge.js)) is the St-column SSOT on MarketPulse Positions and the derivatives Legs grid; priority is auto-paired > orphan. The Legs data pipeline (`expiryPnl.js:buildPositionRowFromBroker()`) must pass `has_gtt`, `pair_group_key` and `is_orphan` through, since a field whitelist once blanked the glyph. `pairGroupSort.js` keys on `${account}|${pair_group_key}`. The two auto-pairing algorithms (`_auto_pair_positions` vs `_classify_mcx_group`) are separate decisions.
Invariant, still in force for chase: it does not consult `pair_group_key` for any execution decision. `AlgoOrder.parent_order_id` remains the only order-level pairing signal execution paths read.
Full history (includes the removed manual-pin feature): CLAUDE_HISTORY.md.

**Draft positions — long-press selection, OrderBook/LogPanel relabel, per-underlying payoff toggle (2026-10-21)** — Draft
rows behave as real positions except for margin, chase, and close (the "bracket" exclusion named in the original 2026-10-21 fix and in PULSE_SPEC.md §4.4.1 is stale — the Bracket feature no longer exists as of the T3.1 removal, flagged not fixed in the spec). Bulk clear is entered from a draft row's long-press or
right-click gesture (`longPress.js`); drafts show a `DRAFT` pill in OrderBook and LogPanel
(`isDraftOrderRow()`, [draftOrderRow.js](frontend/src/lib/data/draftOrderRow.js)). The per-underlying `DRAFT ON` / `DRAFT OFF` payoff toggle is gated in one
place: `_isLegEnabled` calls `isDraftLegIncluded()` ([derivativesMath.js](frontend/src/lib/data/derivativesMath.js)). Spec: [PULSE_SPEC.md](docs/specs/PULSE_SPEC.md) §4.4.1.
Invariant: a draft row is never counted in an order-status chip. The payoff toggle narrows only `source === 'draft'` legs, and only through `_isLegEnabled`. It never hides the Legs or Positions grid row, so Clear stays reachable regardless of toggle state.
Full history: CLAUDE_HISTORY.md.

**Draft sweep at market open, and the unified draft gesture (2026-10-22)** — `_sweep_stale_drafts()` ([background.py](backend/api/background.py)) auto-clears a draft that survives past the next trading-day 08:00 IST boundary, through the same guard the Clear button uses (`orders.py:_draft_delete_by_id`). Draft gestures open the unified [SymbolContextMenu.svelte](frontend/src/lib/SymbolContextMenu.svelte); "Select for clear" is the only path into selection mode.
Invariant: a draft row's gesture opens the one unified menu, like every other row. Selection for clear is reached only through that menu's item, never through a bare gesture.
Full history: CLAUDE_HISTORY.md.

**Auto-pairing is CE/PE-aware, and the Positions grid is per-account (2026-10-17)** — The lot-waterfall key is
`(account, root_symbol, option_type)` in `_auto_pair_positions()` ([positions.py](backend/api/routes/positions.py)) and
`splitPairedLots()` ([lotPairSplit.js](frontend/src/lib/data/lotPairSplit.js)). `option_type` comes from a digit-anchored regex
(`_option_type()` / `_optTypeFallback()`), so equity tickers ending in CE or PE are never read as options. MarketPulse keys rows by
`(account, symbol)` via `mergePositionRows()` ([pulseUnified.js](frontend/src/lib/data/pulseUnified.js)). Spec: [PULSE_SPEC.md](docs/specs/PULSE_SPEC.md) §14.
Full history: CLAUDE_HISTORY.md.

**Underlying-block-order preservation in grid sort composition (2026-10-17)** — MarketPulse (`_pairGroupPostSort`) and
PerformancePage ([perf/+page.svelte](frontend/src/routes/(algo)/admin/perf/+page.svelte)) compute underlying-block anchors first and apply the account/pair sort only within each block; `pairGroupSort.js` orphans are account-scoped.
Invariant: never let an account/pair sort run before a block-anchor computation reads the result — composition order is critical to preserve cross-option grouping.
Full history: CLAUDE_HISTORY.md.

**Hand-rolled-grid column sort SSOT — `columnSort.js` / `columnSort.svelte.js` (2026-11)** — `cycleSortState` and
`applyColumnSort` ([columnSort.js](frontend/src/lib/data/columnSort.js)) are the reusable sort SSOT for any hand-rolled grid, sharing ag-Grid's `SORT_CYCLE` (`algoGridUtils.js`). On the derivatives Legs grid the column sort replaces the pair-group call at the same structural point inside `composeDisplayedCandidates()` ([candidateRowComposition.js](frontend/src/lib/data/candidateRowComposition.js)), and the drafts-last reshuffle still runs after it. Leg accessors read the same pure helpers as the rendered cells (`derivativesMath.js` `legLiveLtp` / `legChgPct` / `legCost`; `lotsForRow.js` `legLotsValue`). Checkbox, St and EV columns are unsortable; Exp Close headers are inert.
Invariant: an account/pair-group sort composition's "no explicit sort" path must stay byte-identical to its pre-column-sort behaviour; a new explicit sort mode only ever REPLACES the default clustering call at the same structural point, never wraps or reorders around it.
Full history: CLAUDE_HISTORY.md.

**Derivatives Legs view is a three-mode dropdown (2026-11-18, commit `efe3dd67`)** — Legs (the default: grouped by account, no CE/PE pairing), Paired (the old CE/PE auto-pairing) and Exp Close. Legs uses `sortRowsByAccountOnly()` ([pairGroupSort.js:199](frontend/src/lib/data/pairGroupSort.js#L199)), selected inside `composeDisplayedCandidates()` ([candidateRowComposition.js:49](frontend/src/lib/data/candidateRowComposition.js#L49)). The underlying-anchor row guard tests `legsTab === 'expiry'`.
Invariant: each mode's no-explicit-sort path is a pure grouping choice. An active column sort still overrides it at the same structural point.
Full history: CLAUDE_HISTORY.md.

**Derivatives Legs grid — St column hidden on the unpaired Legs view; Greeks and Risk as CSS grids (2026-11-18)** — St
(pairing state) is hidden on `legsTab === 'legs'`: each row type guards its St cell with `{#if legsTab !== 'legs'}`
([`+page.svelte:5731`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L5731>), [`:5924`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L5924>),
[`:6077`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L6077>), [`CandidateLegRow.svelte:378`](<frontend/src/routes/(algo)/admin/derivatives/CandidateLegRow.svelte#L378>)).
`class:cand-grid-no-state` ([`+page.svelte:5690`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L5690>)) selects the track list
`.cand-grid.cand-grid-no-state` ([`+page.svelte:7945`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L7945>)), which drops the 28px St track.
Greeks (`.opt-kv-greeks`, [`+page.svelte:7105`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L7105>)) and Risk (`.opt-kv-risk`,
[`+page.svelte:7170`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L7170>), `.kv-pair` `display: contents` at [`:7199`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L7199>)) are CSS grids. Test: `derivatives_legs_paired_expclose_dropdown.spec.js` (track count).
Invariant: a `.cand-grid` row-type template must emit exactly one DOM child per grid track. Adding or
removing a column, such as St, requires updating every row type's markup and its matching
`grid-template-columns` block in lockstep. A guard added to one row type alone silently mis-aligns the
grid.
Full history: CLAUDE_HISTORY.md.

**Derivatives Legs dropdown narrowed; Greeks header decoration; Risk & EV responsive (2026-11-19)** — `.cand-view-select`
is narrower. Greeks headers take the `--grid-header-*` decoration, scoped to `.opt-kv-greeks`. Risk & EV is a 4-track grid
below 1180px and a 6-track grid above it, with a six-cell header row; the `.kv-pair` markup is unchanged.
Invariant: the Risk & EV header's visible cell count and the grid's actual track count are driven by the identical `@media (min-width: 1180px)` query, so they can never disagree.
Tests: `frontend/e2e/derivatives_greeks_risk_restructure.spec.js`, `frontend/e2e/alignment_overflow_audit.spec.js`.
Full history: CLAUDE_HISTORY.md.

---

## UI Card Button Group

Every card that exposes operator actions uses a **button group** for these five actions (show only the subset that applies to that card — omit the rest):

- **Search** — filter/search within card content
- **Expand / Contract** — toggle card height
- **Full screen** — maximise card to viewport
- **Default size** — reset card to default dimensions
- **Download** — export card data (CSV / JSON)

Rule: these buttons must always live inside the shared card button-group slot. Never place them outside the group or inline them ad-hoc. When building a new card, decide at design time which of the five apply.

---

**6D-audit fix batch — payoff-clip, pnl-sync, auth-gating (2026-12-02)** — Five fixes shipped from a full-codebase `/6d-audit` pass, alongside the theoretical-Day-P&L redesign above.
- **Payoff-clip spot anchor, tz-sort crash, account-scope leak** (`backend/api/algo/payoff_clip.py`, `routes/derivatives.py`). The multi-account payoff-clip video generator (`129591390`) had: (1) a last-write-wins spot anchor across accounts' FUT legs (now resolved via the shared `resolve_mcx_option_underlying_future`, with a deterministic front-month tie-break fallback); (2) a guaranteed `TypeError` sorting mixed tz-naive/tz-aware timestamps whenever both tradebook-event and AlgoOrder-fill data existed for the same day (now normalized via `_coerce_aware_ist()`, which interprets a naive datetime as IST wall-clock, never UTC); (3) an account-scope leak via masked-account collisions — `BrokerPnlHistory.account` filtering by a masked string is only safe for a REGISTERED account (`utils.is_account_registered()`, new), since an unregistered account's mask isn't provably unique. `_resolve_accounts_scope()`'s sibling bug (a masked-form collision resolving to "whichever roster entry iterates first") now fails the whole request closed (403) rather than guessing.
- **PNL-sync incremental marker + Dhan off-by-one** (`scripts/dhan_pnl_sync.py`, `scripts/kite_console_pnl_sync.py`). Both scripts run as fresh subprocesses and never called `reload_cache()`, so a marker written by a previous day's run was invisible — Dhan re-pulled its entire history from 2026-04-01 every day, and Kite's real browser login ran daily instead of only after an expiry. Fixed: both call `reload_cache()` before reading the marker. Separately, Dhan marked "synced through today" before that day's trades happened, permanently skipping them — now marks through `end - 1 day`.
- **Trader-scope leak of firm-wide theoretical P&L** (`backend/api/routes/positions_helpers.py:_apply_trader_scope`) — nulled out (the old firm-wide aggregate field is unscoped by nature; the NEW per-row field above needs no separate masking, since an out-of-scope account's rows are already filtered before this point).
- **PageRecorder + Payoff download button — visible-but-disabled for unauthenticated, not hidden** (operator decision). `GridDownloadButton.svelte` gained an additive `disabled` prop; visibility is now `onClick != null || disabled`, so a logged-out/demo-mode visitor sees a greyed control with a "Sign in to ..." tooltip instead of nothing. Threaded through `CardControls`/`CardHeader` as `downloadDisabled`. `PageRecorder.svelte` gained its own `authStore` subscription (same pattern as `NavCard.svelte`'s `isLoggedIn`). On a desktop/laptop browser narrowed below 640px, the record button is icon-only (text labels hidden via CSS), never fully hidden. Safari/macOS: `pageRecorder.js:_displayErrorMessage()` gained a `NotFoundError` branch hinting at System Settings → Privacy & Security → Screen Recording (not Safari-specific — reacts to the real error shape).
- **Correction (2026-12-03): the control IS fully hidden on real mobile phones, by design — the "never fully hidden" line above only holds for a narrowed desktop window.** `PageRecorder.svelte` wraps the whole control in `{#if browser && isRecordingSupported(navigator, window)}` with no `{:else}` (see the header comment there). `isRecordingSupported()` (`pageRecorder.js`) requires `navigator.mediaDevices.getDisplayMedia`, which iOS Safari and Android Chrome/WebView do not expose to web pages at all — confirmed a hard OS/browser platform limitation (same restriction Zoom's own web SDK hits; their mobile apps use iOS ReplayKit / Android MediaProjection, both native-app-only APIs unavailable to a website). No web-app code change can add real screen capture on a phone. Operator decision (2026-12-03): accept the limitation — mobile stays recording-unavailable, confirmed by `e2e/page_recorder_control.spec.js`'s existing "hidden entirely when getDisplayMedia is unsupported" assertion.
- **NavCardBreakdown reopen-freeze + derivatives grid regressions.** `NavCardBreakdown.svelte`'s row-update `$effect` read `rows`/`total` only AFTER an early-return guard — any run where the guard tripped (every time the popup closes) left the effect with zero tracked dependencies, so it never ran again for the rest of the session; fixed by reading both values unconditionally before the guard. `.cand-grid`'s numeric columns (`12d059824`) now use `minmax(max-content, 1fr)` instead of a bare px floor, matching `.byund-grid`'s own convention. `CandidateLegRow.svelte`'s closed-row opacity (`27f88c31c`) no longer dims the sticky pinned cells, which reopened the 2026-11-28 pinned-column bleed-through fix.
- Invariant (payoff-clip): a masked account string is only safe as a filter key when it is provably unique — i.e., the account is registered via `register_accounts()`. An unregistered account's mask must never be used to scope a query against another table.
  Tests: `test_payoff_clip.py` (44→54), `test_dhan_pnl_sync.py`, `test_kite_console_pnl_sync.py`, `test_positions_helpers.py`, `page_recorder_payoff_auth_gating.spec.js`, `nav_card_breakdown_popup.spec.js`, `derivatives_legs_snapshot_scroll_width_consistency.spec.js`.

**Payoff-clip chart parity with the live Payoff chart — legend, breakeven markers, single-transition-leg overlay, colour fix (2026-12-03)** — Six additive items bringing each rendered frame closer to `OptionsPayoff.svelte`, scoped by the operator to explicitly EXCLUDE any "today curve" / historical-implied-vol work (still a separate, deferred design decision — the module's own "No fabricated historical volatility" design principle is untouched).
- **Legend.** `_build_frame_figure()` now draws a legend; the expiry curve carries `label="Exp P&L"` — the exact text the live chart's own legend uses for that curve. A "Breakeven"/"Spot" entry appears only when that marker is actually drawn for the frame (mirrors the live chart's own rule that the legend never advertises a marker it isn't showing).
- **Breakeven markers.** `_compute_breakevens(curve)` ([payoff_clip.py](backend/api/algo/payoff_clip.py)) is a pure function mirroring `OptionsPayoff.svelte`'s `adjustedBreakevens` derivation exactly — linear interpolation between the two curve points bracketing a zero-crossing, never snapped to the nearest grid point, with exact-zero-grid-point duplicates deduped. Drawn amber (`#fbbf24`) dashed with a ₹-labelled price, same literal colours the live chart uses for its own breakeven vertical.
- **Position overlay shows only the ONE leg that caused each frame — never the full held book.** Corrected mid-build from an initial "show every held leg" misreading: each transition frame exists because of one real trade/settlement/devolvement on one symbol, so the overlay must show just that leg. `TimelineFrame` gained `changed_legs: list[dict]` ([payoff_clip.py](backend/api/algo/payoff_clip.py)), populated by diffing consecutive snapshots via `_changed_leg_keys()` — the same per-key test `_legs_changed()` already used, now returning every changed key instead of collapsing to a bool. Computed at both `_build_history_frames()`'s per-day loop and `reconstruct_position_timeline()`'s "today" extension step. Always `[]` for the 'seed' frame (a starting snapshot, not a transition). `render_frame_curve(legs, changed_legs=...)` masks `changed_legs` via `_build_transition_rows()` (account masked via `mask_account()` before anything reaches `_build_frame_figure()`) into a `transition_legs` payload key, defensively capped at `MAX_TRANSITION_LEGS=4` with a "+N more" row for the rare multi-symbol-same-day case — the curve itself is UNAFFECTED, always built from the frame's full `legs` (the combined book), never narrowed to just what changed. Drawn as plain `fig.text()` lines in a fixed bottom band (`_OVERLAY_BAND`, sized for the worst case so the plot area never jitters frame-to-frame), not an `ax.table()`.
- **Zero-P&L line** — re-verified, now the live chart's own literal `rgba(255,255,255,0.25)` solid (was an approximated grey dashed).
- **Colour/style polish** — pulled from `OptionsPayoff.svelte`'s own literals, never guessed: expiry curve `#7dd3fc` dashed (was `#38bdf8` solid), muted axis labels `#7e97b8`.
- **Spot marker — real fix, not just polish.** Changed from amber dotted to cyan `#22d3ee` solid, matching the live chart's own spot line exactly. The old amber/dotted spot marker was the SAME colour as the breakeven marker — the two were visually indistinguishable on a rendered frame.
- Invariant: the payoff-clip's position overlay shows exactly the leg(s) that caused a given frame's transition, never the full currently-held book; the payoff curve itself always reflects the full combined book regardless. `changed_legs`/`transition_legs` masking follows the same `mask_account()`-before-render guarantee the rest of this module already gives every other account-bearing value.
  Tests: `test_payoff_clip.py` (54→82): `TestChangedLegsTransitionDiff`, `TestComputeBreakevens`, `TestBuildTransitionRows`, `TestRenderFrameCurveTransitionWiring`, `TestFrameFigureLegendAndMarkers`, `TestTransitionOverlayRendering`.

## Future direction

**Future multi-market extensibility (operator note, 2026-11-25, no timeline, applies to new work
only)** — This codebase may eventually extend to US markets (equity, options, commodities). When
writing NEW code, prefer parameterized timezone/market-hours/holiday-calendar handling over
hardcoded IST/NSE/MCX literals where it costs little to do so (e.g. pass a timezone/exchange-
calendar identifier through rather than assuming IST, reuse this codebase's existing calendar-gate
abstractions — `exchange_schedule`, `market_special_sessions`, `_segment_is_open()` — rather than a
new IST-only check). This does NOT mean retrofitting existing IST-specific code, and does NOT mean
building US-market support now — it's a preference to apply when touching new code, nothing more.

**Kite Console P&L, tradebook and ledger backfill — Playwright over the Kite web Console (2026-11-27)** —
Kite Connect has no historical trade or P&L report, so [scripts/kite_console_pnl_sync.py](scripts/kite_console_pnl_sync.py)
drives the Kite Console web UI offline. It must never place orders. It runs standalone (outside
`ramboq_api`/`ramboq_conn`); the operator owns the schedule. The module docstring is the reference for selectors.
- **Modes.** `--mode backfill` pulls all segments from `_BACKFILL_START` ([kite_console_pnl_sync.py:233](scripts/kite_console_pnl_sync.py#L233)).
  `--mode sync` pulls derivatives and commodities on the first trading day on or after an unsynced MCX/NFO expiry
  (`should_sync_today()`, [:1785](scripts/kite_console_pnl_sync.py#L1785); marker `task_markers.kite_console_pnl_sync_last_expiry_date`, [:246](scripts/kite_console_pnl_sync.py#L246)). Missed runs catch up.
- **CLI.** `--account`, `--segment` (`equity`/`derivatives`/`commodities`), `--ledger-only`, `--dry-run` ([:2792-2834](scripts/kite_console_pnl_sync.py#L2792)). Each segment gets a fresh browser.
- **Chunking and dedup.** `chunk_by_calendar_month()` ([:1832](scripts/kite_console_pnl_sync.py#L1832)); `resolve_sync_plan()` ([:1884](scripts/kite_console_pnl_sync.py#L1884), `_SYNC_RANGE_LOOKBACK_DAYS = 70` [:241](scripts/kite_console_pnl_sync.py#L241), 35-day fallback [:245](scripts/kite_console_pnl_sync.py#L245)). `ingest_rows()` ([:1547](scripts/kite_console_pnl_sync.py#L1547)) upserts `ON CONFLICT (account, report_type, dedup_key)`; tradebook keys on `trade_id`, P&L on (symbol, expiry, range); `build_dedup_key()` [:1423](scripts/kite_console_pnl_sync.py#L1423).
- **Cooloff isolation.** `KiteConsoleConnection` ([:855](scripts/kite_console_pnl_sync.py#L855)) uses its own cooloff file, `/tmp/ramboq_kite_console_login_cooloff.json` ([:292](scripts/kite_console_pnl_sync.py#L292)), never the live `_KITE_LOGIN_COOLOFF_PATH`, so neither blocks the other. Only login-step failures (`ConsoleLoginError`, [:299](scripts/kite_console_pnl_sync.py#L299)) arm it; scrape failures (`ConsoleStructuralError`, [:321](scripts/kite_console_pnl_sync.py#L321)) never do.
- **Known residual, open (not fixed).** `sync_account()` holds the live path's cross-process login lock for the whole browser login; that can outlast the 30s timeout and make a concurrent live REST re-login raise `BrokerNetworkError`. The console object also loads the live cached token on construction (inert today, harmful if a caller used it).
- **Credentials.** `load_active_kite_accounts()` ([:977](scripts/kite_console_pnl_sync.py#L977)) and `build_console_secrets_blob()` ([:1001](scripts/kite_console_pnl_sync.py#L1001)) read `broker_accounts`, never `secrets.yaml`.
- **Masking.** Full active roster registered; download names built from the masked account ([:845](scripts/kite_console_pnl_sync.py#L845)); diagnostics dir mode 0700 ([:341-369](scripts/kite_console_pnl_sync.py#L341)).
- **Alerts.** `alert_critical()` ([:1046](scripts/kite_console_pnl_sync.py#L1046)) logs one tagged CRITICAL then runs `_flush_and_dispatch_once()` ([:1026](scripts/kite_console_pnl_sync.py#L1026)), since a short-lived process never starts `log_store.run_forever()`.
- **Reconciliation.** `reconcile_against_daily_book()` ([:2627](scripts/kite_console_pnl_sync.py#L2627)) via `compare_pnl_groups()` ([:2505](scripts/kite_console_pnl_sync.py#L2505)); disagreements go to `alert_pnl_reconciliation_disagreement()` ([:2752](scripts/kite_console_pnl_sync.py#L2752)) → `pnl-reconciliation-alert` ([event_agents.py:2889](backend/api/algo/event_agents.py#L2889)), an FYI on `telegram_info`.
- **Selectors** are verified in the docstrings of `verify_logged_in()` / `navigate_to_reports()` ([:475-641](scripts/kite_console_pnl_sync.py#L475)).
- **Storage.** Rows in `KiteConsolePnlSync` ([models.py:2637](backend/api/models.py#L2637); `broker` default [models.py:2777](backend/api/models.py#L2777)). Raw downloads kept under `data/kite_console_downloads/` ([:231](scripts/kite_console_pnl_sync.py#L231)), never deleted.
- Invariant: a Console scrape never changes the live trading account's login state. The masked
  account is the only account identity written to disk, to logs, or into an alert.

**A stale CSV export from the immediately-preceding chunk blocked every commodities sync, and with
it `entry_baseline_reconcile.py` (2026-12-04)** — The daily MTD trigger's commodities tradebook chunk
CRITICAL-failed on every real run with `N row(s) have a trade_date outside the requested range`,
`N` matching the already-ingested PREVIOUS month's own row count exactly (202/179 for the two live
accounts). Because this sync never completed, `task_markers.kite_console_pnl_sync_last_mtd_end_date`
was never written, which is the marker `entry_baseline_reconcile.py` requires before it runs at all —
confirmed via a direct prod DB query (zero rows under that key) and a byte-for-byte md5 match across
all 3 retry downloads, every row dated in the prior month, zero rows in the requested month.
- **Root cause, confirmed via live diagnostics, not guessed.** Kite Console's on-page render and
  `#date_fetched_label` were already correctly showing the NEW month ("Showing page 1 (rows 1 - 20
  out of 135)", label `2026-11-01` to `2026-11-30`), while the CSV-export endpoint still served the
  PREVIOUS chunk's own file in full — not a timezone bug (dates came verbatim from Kite's own CSV,
  never locally derived) and not a `chunk_by_calendar_month()` off-by-one (the requested boundaries
  were correct; only the download's content was stale). The existing 3-attempt retry has no
  inter-attempt wait, so it could not reliably outrun this.
- **Fix, two parts, in [scripts/kite_console_pnl_sync.py](scripts/kite_console_pnl_sync.py).**
  (1) `validate_tradebook_rows()` gained `drop_out_of_range` (mirrors `validate_ledger_rows()`'s own
  param, `d < start` only, never `d > end`, never an unparseable date): a genuine small-MINORITY
  carried-forward prefix is filtered and logged, never fatal; when out-of-range rows are a `>=`
  majority (including the all-rows case this incident actually hit), it raises
  `StaleReportContentError` — never silently returns an empty/filtered result, which would otherwise
  let `sync_account()` mark the chunk `tradebook_confirmed_empty` and risk the pnl confirmed-empty
  fallback fabricating a zero-P&L row for a month with real trades. (2) `KiteConsoleReportsPage.
  trigger_download()` gained an `attempt`-keyed escalating wait (`exponential_backoff_seconds`,
  `_CSV_EXPORT_STALENESS_WAIT_BASE_S`/`_CAP_S` = 5s/20s) between the confirmed-fresh render and the
  download click, for tradebook/ledger only — giving the slower CSV-export endpoint real wall-clock
  time to catch up. `_ingest_one_report()`'s except clause now also catches `StaleReportContentError`
  (a `ConsoleStructuralError`, not a `ReportValidationError`), so this failure mode degrades one
  chunk only, never aborts the rest of that account's segments.
- **Not independently confirmed against Kite's own undocumented CSV-regeneration latency** — the
  5s/20s values are a reasoned estimate from the real retry-interval evidence (~1.8s apart, stale for
  5-10s across fresh page loads), not a timed measurement of exactly how long the endpoint needs.
  **Watch the next real 05:30 IST run**: commodities tradebook `[KITE-CONSOLE-SYNC] ... attempt N/3`
  lines should now show attempt 2 or later succeeding (not 3/3 exhausted), and
  `task_markers.kite_console_pnl_sync_last_mtd_end_date` should appear in `settings` afterward. If the
  wait proves insufficient, raise `_CSV_EXPORT_STALENESS_WAIT_BASE_S`/`_CAP_S` rather than reintroducing
  a blanket retry-count increase.
- Tests: `backend/tests/test_kite_console_pnl_sync.py` — `TestValidateTradebookRowsDropOutOfRange`,
  `TestSyncAccountTradebookDropOutOfRangeWiring`, `TestTriggerDownloadStalenessWait`,
  `TestScrapeOneChunkStaleTradebookRecovery` (full real-incident shape: recovers once a later attempt
  returns fresh content; still fails loud, never silently swallowed, if every attempt stays stale).
- Invariant: a tradebook chunk's stale-content detection must distinguish a genuine small-minority
  carried-forward prefix (filter, never fatal) from a majority/all-stale download (raise loud, never
  silently treated as "nothing to ingest this month") — and either outcome degrades one chunk only,
  never the rest of an account's sync or the completion marker a later, genuinely clean run would need
  to write.

**A pnl-only segment failure (Playwright navigation timeout on `commodities/pnl`) was blocking the
MTD marker — and with it `entry_baseline_reconcile.py` — indefinitely (2026-12-05)** — Confirmed live
incident, distinct from the 2026-12-04 stale-CSV entry above: tonight's run had every tradebook and
ledger chunk for both accounts succeed (on retry), but `commodities/pnl` for one account exhausted all
3 attempts navigating to `console.zerodha.com/reports/pnl` (`Locator.wait_for: Timeout 45000ms
exceeded`). `main()` previously called `mark_mtd_synced_through()` only when `exit_code == 0` for the
WHOLE run — every segment, every account, including `pnl` — even though `entry_baseline_reconcile.py`
(the marker's only real consumer) filters strictly on `report_type == "tradebook"` and never reads
`pnl` rows at all. A single flaky P&L-page load therefore permanently stalled the entry-baseline
backfill, day after day, with no way to recover short of a fully-clean run across every
account/segment/report-type combination.
- **Fix, in [scripts/kite_console_pnl_sync.py](scripts/kite_console_pnl_sync.py).** `SyncOutcome`
  gained `ok_tradebook_ledger: bool | None = None`, set from the non-pnl subset of `segment_errors`
  inside `sync_account()`'s own per-chunk loop (the loop already knows each chunk's `report_type`
  directly — never parsed back out of a rendered label string). `None` (the default) auto-mirrors `ok`
  via `__post_init__`, so every pre-fix call site/test that doesn't know about the new field keeps the
  exact old all-or-nothing semantics; only the real segment-loop return sets it explicitly to the
  finer-grained value. `main()`'s marker-advancement logic was extracted into
  `_advance_sync_mode_markers()` (also fixes a C(20)→D(24) CC-gate regression the new branch would
  otherwise have caused): on a fully clean run (`exit_code == 0`) both markers and reconciliation
  advance exactly as before; on a run where `exit_code != 0` but every account's
  `ok_tradebook_ledger` is True (tradebook+ledger clean, only `pnl` failed somewhere), ONLY the MTD
  marker advances — the expiry marker and `_run_reconciliation_and_alert()` (which DOES need real pnl
  ground truth) stay gated on the stricter, unchanged `exit_code == 0`. Ledger stays in the
  "must-succeed" set alongside tradebook — conservative, since nothing proves it's safe to exclude;
  only `pnl` was proven unnecessary for this marker's one consumer.
- **Why not just remove `entry_baseline_reconcile.py`'s dependency on this marker instead?**
  Considered and rejected: that dependency is the deliberate guard against reading tradebook data for
  a day its own sync hasn't confirmed complete — this job permanently skips a transition
  (`skipped_no_trade`) once it finds no matching trade and never revisits that day once its cursor
  passes it, so reading mid-sync/unconfirmed data risks a permanent false-negative for a trade that
  simply hadn't synced yet. Narrowing the marker's OWN gating (this fix) restores forward progress
  without reopening that risk.
- Tests: `backend/tests/test_kite_console_pnl_sync.py` — `TestSyncOutcomeOkTradebookLedgerDefault`,
  `TestSyncAccountOkTradebookLedgerWiring`, `TestMtdMarkerPnlOnlyFailureFix`.
- Invariant: the MTD marker (`task_markers.kite_console_pnl_sync_last_mtd_end_date`) advances whenever
  every account's tradebook+ledger data for this run came in clean, independent of whether an
  unrelated `pnl` chunk failed. The expiry marker and the daily_book reconciliation stay gated on the
  stricter, full-run `exit_code == 0` — this fix only ever narrows what can block the MTD marker
  specifically, never the other two.

Full incident history: CLAUDE_HISTORY.md.

**Dhan historical trade and ledger backfill — REST SDK, not a browser (2026-11-27)** —
[scripts/dhan_pnl_sync.py](scripts/dhan_pnl_sync.py) mirrors the Kite Console backfill's mode, CLI and table, but calls Dhan's
REST endpoints (`Statement.get_trade_history`, `Statement.ledger_report`; [dhan_pnl_sync.py:7-12](scripts/dhan_pnl_sync.py#L7)).
- **Shared token, by design.** It never builds its own `DhanConnection`: Dhan allows one active token per source IP, so a second
  session would invalidate conn_service's live token. It calls `Connections().rebuild_from_db()` once and resolves accounts via
  `backend.brokers.registry.get_broker()` ([dhan_pnl_sync.py:14-39](scripts/dhan_pnl_sync.py#L14)).
- **Adapter methods.** `DhanBroker.funds_ledger()` ([dhan.py:1007](backend/brokers/adapters/dhan.py#L1007)),
  `ledger_entries_raw()` ([:1037](backend/brokers/adapters/dhan.py#L1037)), `trade_history()` ([:1092](backend/brokers/adapters/dhan.py#L1092)). The SDK ledger call is `ledger_report` (not `get_ledger_report`; commit `198277260`) in [dhan.py:1013-1020](backend/brokers/adapters/dhan.py#L1013) and [:1073](backend/brokers/adapters/dhan.py#L1073).
- **Deploy coupling.** These live in `backend/brokers/`: they need a prod deploy with `CONN_TOUCHED`. Against a stale conn_service
  every account fails with a clean `BrokerError` ([dhan_pnl_sync.py:41-51](scripts/dhan_pnl_sync.py#L41)).
- **Scope.** Only `tradebook` and `ledger` rows; Dhan has no P&L-statement endpoint, so `report_type='pnl'` is never produced.
- **Unverified against a live account** (no credentials at build time). Client-id key spellings are scrubbed by
  `_dhan_scrub_client_id()` ([dhan_pnl_sync.py:61-67](scripts/dhan_pnl_sync.py#L61)).
- **Known defect, open (not fixed).** When a lot size is uncached, `_normalise_trades()` falls back to a raw quantity that may be in
  lots, not contracts, logging only a WARNING ([dhan_pnl_sync.py:476-488](scripts/dhan_pnl_sync.py#L476)).
- Invariant: a Dhan backfill never opens a second session against the live Dhan token. Its rows
  carry `broker='dhan'` in the shared table.

Full incident history: CLAUDE_HISTORY.md.

**Daily MTD (month-to-date) refresh — the current month's realized P&L is now kept fresh every
05:30 IST wake-up, for every segment including equity, independent of the expiry trigger
(2026-12-03)** — Before this, `scripts/kite_console_pnl_sync.py --mode sync` (already piggybacked
onto the 05:30 wake-up via `background.py:_daily_pnl_sync_cycle()`/`_spawn_daily_pnl_sync()`) did
nothing at all unless an NFO/MCX expiry trigger was due that day (`should_sync_today()`), and even
then its range ended at the EXPIRY DATE, never extended through "yesterday" — so an in-progress
month's own P&L (the "Historical Performance" MTD row) only ever advanced on an expiry morning,
and `equity` (which has no expiry concept — `_SEGMENT_FOR_EXCHANGE` never maps anything to it) had
no ongoing trigger at all, only the one-time `--mode backfill`.
- **Two independent plans, unioned, one login.** `resolve_combined_sync_plan(today)`
  ([kite_console_pnl_sync.py](scripts/kite_console_pnl_sync.py)) builds the pre-existing,
  UNCHANGED `expiry_plan` (`resolve_sync_plan()`, still never includes `equity`) AND the new,
  always-on `mtd_plan` (`build_mtd_plan()`, every segment including `equity`), then merges them via
  `_union_plans()` (min start, max end per segment — the identical union rule `resolve_sync_plan()`
  already uses for two exchanges sharing one segment). A segment due for BOTH reasons on the same
  morning gets exactly ONE merged range and ONE `sync_account()` call/Console login, never two.
  `main()`'s `sync` branch calls this instead of the old bare `should_sync_today()` early-return;
  `backfill` is untouched.
- **`end` is the last COMPLETED trading session, never bare `today - 1`.** `resolve_mtd_end_date()`
  reuses `backend.api.routes.brokers._last_completed_trading_session_date()` — the SAME NSE-
  calendar floor-walk the closed-hours books-refresh path already uses — never a second,
  independently-invented derivation. This lets a weekend/holiday morning skip the Console login
  entirely (see the marker below) instead of doing a pointless re-login for a day that can only
  reproduce yesterday's own already-ingested content.
- **`build_mtd_plan(end, last_mtd_synced)`** is pure: `start = end.replace(day=1)` anchors the
  range to the CALENDAR MONTH OF `end`, never of "today" — critical at a month rollover, where
  `end` is still the prior month's own final trading day; anchoring to today's month would hand
  `chunk_by_calendar_month()` an inverted range that silently returns `[]`, dropping the prior
  month's last trading day from ever being pulled. Returns `{}` once `end <= last_mtd_synced` — a
  resource optimisation only (skip the browser login), never a correctness requirement: a genuine
  re-pull of the same (account, segment, `pull_range_start`) is always safe per
  `_pnl_ranked_latest_subquery()`'s own "latest `pull_range_end` wins" rule, and both
  `_find_pnl_duplicate_groups()`/`_assert_pnl_not_cross_run_duplicate()` already exclude same-
  `pull_range_start` batches from the duplicate-content check.
- **Separate marker.** `task_markers.kite_console_pnl_sync_last_mtd_end_date`
  (`load_last_mtd_synced_through()`/`mark_mtd_synced_through()`) — deliberately NOT
  `_SYNC_MARKER_KEY`. `main()` advances each marker only when ITS OWN trigger actually contributed
  to that run's plan: advancing the expiry marker on an MTD-only morning would corrupt
  `should_sync_today()`'s own catch-up logic for a future missed expiry cycle; the backfill branch
  now also advances the MTD marker on success (mirroring the pre-existing expiry-marker-on-backfill
  efficiency fix), so the first MTD-only run right after a backfill doesn't immediately re-pull the
  current month.
- **Reconciliation now effectively runs every weekday morning**, not only on an expiry morning —
  `_run_reconciliation_and_alert()` fires whenever either `expiry_plan` or `mtd_plan` contributed.
  This is an accepted, beneficial side effect (daily ground-truth checking), not a regression.
- **Dhan is explicitly OUT of scope — already fully covered by a DIFFERENT, pre-existing
  mechanism.** `scripts/dhan_pnl_sync.py`'s default `--mode sync` already runs unconditionally,
  daily, with no expiry gate (added 2026-12-01). But Dhan never writes `report_type='pnl'` (only
  `tradebook`/`ledger`/`pnl_derived` — see the Dhan entry above), and
  `get_pnl_by_account_month()`/`get_accumulated_pnl()` filter strictly on `report_type == "pnl"`
  (`pnl_history.py`). So Dhan accounts are, and remain, structurally absent from the MTD/account-
  month table regardless of this change — flagged for the operator, not a defect this feature
  introduces or could fix without a much larger redesign (Dhan has no P&L-statement endpoint at
  all).
- **Known residual, flagged not fixed: login-lock contention becomes a daily event.** Per the
  "Cooloff isolation" bullet above, the Console login holds the SAME `_cross_process_login_lock()`
  file lock the live REST path's `get_kite_conn()` uses, for the whole browser login — previously
  only a concern on an expiry morning, now potentially every weekday morning. `ramboq_api`'s own
  in-process 05:30 token-refresh block (`background.py`, inside `_hr_run_once()`) is a no-op under
  `RAMBOQ_USE_CONN_SERVICE=1` (the deployed default), so the realistic contention is with
  `ramboq_conn`'s own lazy/on-demand Kite login, not with this process. Not fixed in this change —
  monitor for `BrokerNetworkError`-shaped failures around 05:30 if this becomes a real problem.
- Tests: `backend/tests/test_kite_console_pnl_sync.py` — `TestBuildMtdPlan`, `TestUnionPlans`,
  `TestMtdMarkerPersistence`, `TestResolveCombinedSyncPlan`,
  `TestExpiryMarkerNeverAdvancesOnAnMtdOnlyDay`, `TestResolveMtdEndDate`, plus the pre-existing
  `TestGetPnlByAccountMonth::test_in_progress_month_resynced_three_times_counts_once` (already
  proves the exact "daily growing `pull_range_end`, latest wins" shape this trigger produces, on
  the real `_pnl_ranked_latest_subquery()` — no change was needed there).
- Invariant: on any given morning, a segment due for both the expiry trigger and the MTD trigger
  gets exactly one merged plan entry and one Console login. Each marker advances only when its own
  trigger genuinely contributed. `build_mtd_plan()`'s range is always anchored to the calendar
  month of its own `end`, never of "today".

Full incident history: CLAUDE_HISTORY.md.

**History API and MCP tools — historical order, trade, funds and Console P&L read surfaces (2026-11-27)** —
[backend/api/routes/history.py](backend/api/routes/history.py) exposes GET routes under `/api/admin/history/`, gated by `view_audit`:
`/orders` ([:882](backend/api/routes/history.py#L882)), `/trades` ([:935](backend/api/routes/history.py#L935)),
`/funds` ([:988](backend/api/routes/history.py#L988)), `/realized-pnl` ([:1053](backend/api/routes/history.py#L1053)),
`/tradebook` ([:1108](backend/api/routes/history.py#L1108)), `/ledger` ([:1178](backend/api/routes/history.py#L1178)),
`/pnl-summary` ([:1234](backend/api/routes/history.py#L1234)).
- **Name clash.** `/trades` and `/funds` are `daily_book` snapshots; the Console data is `/tradebook` and `/ledger` ([history.py:28-34](backend/api/routes/history.py#L28)).
- **Sources.** `/realized-pnl` and `/pnl-summary` go through `get_accumulated_pnl()` ([kite_console_pnl_sync.py:2351](scripts/kite_console_pnl_sync.py#L2351)).
- **`broker` filter.** `/realized-pnl` and `/pnl-summary` accept only `kite` or no value; other values return empty until `get_accumulated_pnl()` gains a `broker` kwarg ([history.py:39-50](backend/api/routes/history.py#L39)).
- **MCP tools.** Seven read tools in [kite_server.py](backend/mcp/kite_server.py): `get_order_history` ([:955](backend/mcp/kite_server.py#L955)),
  `get_trade_history` ([:1007](backend/mcp/kite_server.py#L1007)), `get_funds_history` ([:1049](backend/mcp/kite_server.py#L1049)),
  `get_realized_pnl_history` ([:1083](backend/mcp/kite_server.py#L1083)), `get_historical_tradebook` ([:1136](backend/mcp/kite_server.py#L1136)),
  `get_historical_ledger` ([:1198](backend/mcp/kite_server.py#L1198)), `get_pnl_summary` ([:1253](backend/mcp/kite_server.py#L1253)). None needs a confirm token.
- **Reconciliation is pushed, not pulled.** Disagreements reach the operator via `pnl-reconciliation-alert` ([event_agents.py:2889](backend/api/algo/event_agents.py#L2889)); these endpoints never report it.
- Invariant: the GET routes never write. Every row a route returns is already in an audited table.

Full incident history: CLAUDE_HISTORY.md.

**`hedge_pct` — auto-staged hedge leg, DSL param and Chain-tab Hedge checkbox (2026-11-28)** — A further-OTM,
opposite-side option on the parent's underlying, expiry and type, sized to ~`hedge_pct`% of parent premium. Distinct from the
removed Bracket wing and from MCX netting; do not unify ([hedge_strike.py:12-20](backend/api/algo/hedge_strike.py#L12)).
- **DSL.** Optional number on `place_order` ([agent_grammar.yaml:1207](backend/config/grammars/agent_grammar.yaml#L1207)) and `order` ([:1307](backend/config/grammars/agent_grammar.yaml#L1307)); NFO options only.
- **Server.** `_action_place_order()` ([actions_live.py:1015](backend/api/algo/actions_live.py#L1015)) reads `params.hedge_pct` ([:1177](backend/api/algo/actions_live.py#L1177), [:1209](backend/api/algo/actions_live.py#L1209)). Helpers: `_al_hedge_precheck_symbol()` [:359](backend/api/algo/actions_live.py#L359), `_al_hedge_close_guard()` [:427](backend/api/algo/actions_live.py#L427), `_al_hedge_precheck_and_guard()` [:487](backend/api/algo/actions_live.py#L487), `_al_resolve_hedge_plan()` [:639](backend/api/algo/actions_live.py#L639), `_al_prepare_hedge_leg()` [:711](backend/api/algo/actions_live.py#L711), `_al_resolve_and_prepare_hedge()` [:777](backend/api/algo/actions_live.py#L777), `_al_handle_hedge_chase_outcome()` [:888](backend/api/algo/actions_live.py#L888), `_al_detect_hedge_pairing_issue()` [:927](backend/api/algo/actions_live.py#L927).
- **Strike search.** `resolve_hedge_strike()` ([hedge_strike.py](backend/api/algo/hedge_strike.py)) accepts a ±50% band (`_TOLERANCE_FRACTION` [:44](backend/api/algo/hedge_strike.py#L44)).
- **Never blocks the parent.** A close, non-option symbol or no in-tolerance candidate silently skips ([agent_grammar.yaml:1204-1206](backend/config/grammars/agent_grammar.yaml#L1204)). A post-dispatch exception alerts.
- **Chain tab.** Hedge checkbox [OptionChainTab.svelte:1563](frontend/src/lib/order/OptionChainTab.svelte#L1563); defaults 50% BUY / 25% SELL ([:135-136](frontend/src/lib/order/OptionChainTab.svelte#L135)). Staged by `_maybeStageHedgeLeg()` ([:873](frontend/src/lib/order/OptionChainTab.svelte#L873)) carrying `_hedgeParentKey`/`_hedgeParentSig` ([:921-922](frontend/src/lib/order/OptionChainTab.svelte#L921)); never a merge or netting target ([:708](frontend/src/lib/order/OptionChainTab.svelte#L708), [:735](frontend/src/lib/order/OptionChainTab.svelte#L735)); re-synced or removed on parent change ([:977-1006](frontend/src/lib/order/OptionChainTab.svelte#L977)).
- **Duplicated on purpose.** JS `resolveHedgeStrike()` ([spreadGate.js:165](frontend/src/lib/data/spreadGate.js#L165)) mirrors the Python rules ([hedge_strike.py:4-10](backend/api/algo/hedge_strike.py#L4)).
- **Console DSL gap (open).** The Console parser does not reference `hedge_pct`; saved agents carry it via the backend catalog only ([AGENTS_GRAMMAR_EBNF.md](docs/specs/AGENTS_GRAMMAR_EBNF.md), "Actions").
- Invariant: a hedge is never staged for a close, never blocks its parent, and never merges into a
  manually staged leg.
- **Close-guard ordering (2026-11-28, `f9708b2f9`, `ecd2ac906`).** The precheck and close guard run before `parent_task` is created ([actions_live.py:1190](backend/api/algo/actions_live.py#L1190), called at [:1176-1178](backend/api/algo/actions_live.py#L1176)), because a fast close fill could flatten the account before the position read in `_al_hedge_close_guard()` ([actions_live.py:427](backend/api/algo/actions_live.py#L427)). The slow half runs after dispatch.
- **Guard timeout.** `_AL_HEDGE_GUARD_TIMEOUT_S = 8` ([:484](backend/api/algo/actions_live.py#L484), [:535-538](backend/api/algo/actions_live.py#L535)); on timeout it fails safe to no hedge ([:542-550](backend/api/algo/actions_live.py#L542)). Deliberately not chase's 30s ([chase.py:1186](backend/api/algo/chase.py#L1186)); precedent `_BROKER_ORDERS_TIMEOUT = 8` ([orders_helpers.py:604](backend/api/routes/orders_helpers.py#L604)).
- **Post-dispatch exception alerts** via `_al_hedge_prepare_failure_alert()` ([:683](backend/api/algo/actions_live.py#L683), call [:855-858](backend/api/algo/actions_live.py#L855)).
- **Known residual, open (operator decision).** The guard timeout branch ([:542-550](backend/api/algo/actions_live.py#L542)) and the guard's generic `except Exception` ([:551-557](backend/api/algo/actions_live.py#L551)) skip the hedge with a WARNING only, no alert; the parent proceeds unhedged.
- Tests: `backend/tests/test_hedge_leg_actions.py` (timeout case [:1525-1545](backend/tests/test_hedge_leg_actions.py#L1525); call order [:1230-1260](backend/tests/test_hedge_leg_actions.py#L1230)).

Full incident history: CLAUDE_HISTORY.md.

**News accumulates and never truncates; tighter dedup; 2-year retention; Gemini Market Outlook tab (2026-12-04)** —
`news_headlines` is topped up daily, never wiped. The 05:30 IST cycle no longer truncates, and the table is
purged only by age.
- **Accumulate, not reset.** `_perform_news_daily_refresh_once()` ([news.py:649](backend/api/routes/news.py#L649))
  replaced the old `_perform_news_reset_once`. It runs the same `_accumulate_fresh_into_db()`
  ([news.py:596](backend/api/routes/news.py#L596)) purge-then-insert core as the live `_fetch_and_accumulate()`
  ([news.py:607](backend/api/routes/news.py#L607)). There is no `DELETE`. Thin wrapper:
  `_perform_news_refresh_once()` ([background.py:1371](backend/api/background.py#L1371)).
- **Dedup.** `_title_fingerprint()` ([news.py:183](backend/api/routes/news.py#L183)) uses the FULL informative
  token set from `_title_tokens()` ([news.py:166](backend/api/routes/news.py#L166)); the old `[:10]`
  alphabetical slice is gone. A second check, `_is_near_duplicate()` ([news.py:205](backend/api/routes/news.py#L205)),
  applies Jaccard `|A∩B|/|A∪B|` at `_JACCARD_DUP_THRESHOLD = 0.75` ([news.py:162](backend/api/routes/news.py#L162)).
  Jaccard runs only in `_insert_new_headlines()` ([news.py:469](backend/api/routes/news.py#L469)), against
  new items plus the window's surviving token sets. It is never pairwise across the table.
- **Dedup window.** `_DEDUP_WINDOW_DAYS = 30` ([news.py:160](backend/api/routes/news.py#L160)) scopes
  `_purge_stale_db_rows()` ([news.py:413](backend/api/routes/news.py#L413)). Rows older than the window are never
  touched by dedup. This is a performance bound only.
- **Display window with a staleness fallback.** `_DISPLAY_WINDOW_DAYS = 7` ([news.py:161](backend/api/routes/news.py#L161))
  caps the two display reads, `_build_news_response_from_db()` ([news.py:578](backend/api/routes/news.py#L578))
  and `_fetch_and_accumulate()`'s final read. Both go through `_query_display_rows()` ([news.py:548](backend/api/routes/news.py#L548)).
  If the 7-day window is empty, it falls back to the latest `_DISPLAY_FALLBACK_LIMIT = 100` rows
  ([news.py:545](backend/api/routes/news.py#L545)) and marks the response `stale=True, source="snapshot-fallback"`.
  This keeps a dead RSS feed or an un-migrated dev table from showing blank.
- **2-year retention, once per IST year.** `_perform_news_retention_purge_once()` ([news.py:774](backend/api/routes/news.py#L774))
  deletes rows older than `_NEWS_RETENTION_YEARS = 2` ([news.py:163](backend/api/routes/news.py#L163)). It runs only
  when `_news_retention_purge_needed()` ([news.py:717](backend/api/routes/news.py#L717)) sees a stored year
  (`news.last_retention_purge_year`, [news.py:714](backend/api/routes/news.py#L714)) that differs from the
  current IST year. The marker is read with a direct settings-table SELECT, never the cached `get_string()`.
  The check is year-comparison, so it is catch-up-safe after downtime.
- **Index.** `ix_news_headlines_published_at` already exists ([database.py:701](backend/api/database.py#L701)).
  No new index was added. `NewsHeadline.published_at` is at [models.py:1834](backend/api/models.py#L1834).
- **Market Outlook table and generation.** `MarketOutlook` ([models.py:1675](backend/api/models.py#L1675)) has the
  same id=1 upsert shape as `MarketReport` ([models.py:1662](backend/api/models.py#L1662)).
  `get_market_outlook()` ([genai_api.py:248](backend/shared/helpers/genai_api.py#L248)) mirrors
  `get_market_update()` ([genai_api.py:173](backend/shared/helpers/genai_api.py#L173)). It reuses
  `_get_portfolio_details()` for holdings and positions, and takes that day's `MarketReport` content plus the
  7-day headlines. It returns `None` on any failure, and it never gives a numeric price forecast. Shared
  markdown cleanup is `_clean_genai_markdown()` ([genai_api.py:153](backend/shared/helpers/genai_api.py#L153)).
- **Cycle wiring.** `_daily_content_refresh_cycle()` ([background.py:1553](backend/api/background.py#L1553))
  runs market, then news, then outlook (`_attempt_outlook_refresh_if_ready()`, [background.py:1540](backend/api/background.py#L1540)),
  then the retention purge ([background.py:1589](backend/api/background.py#L1589)). The outlook step attempts
  generation only after BOTH market and news succeed that day. `_outlook_needs_refresh_today()`
  ([background.py:1381](backend/api/background.py#L1381)) and `_perform_outlook_refresh_once()`
  ([background.py:1488](backend/api/background.py#L1488)) mirror the market pair. The retry loop hard-stops at 08:00 IST.
- **Serving.** `GET /api/market/outlook` is `MarketController.get_market_outlook` ([market.py:314](backend/api/routes/market.py#L314)).
  Prod reads the row through `_db_only_outlook()` ([market.py:150](backend/api/routes/market.py#L150)),
  which has no Gemini fallback. Dev proxies prod over loopback via `_dev_outlook_content()`
  ([market.py:188](backend/api/routes/market.py#L188)) and `fetch_from_prod()`.
- **Prompt keys.** `genai_outlook_system_msg` ([frontend_config.yaml:169](backend/config/frontend_config.yaml#L169))
  and `genai_outlook_user_msg` ([frontend_config.yaml:170](backend/config/frontend_config.yaml#L170)).
- **Out of scope.** The future "AI drafts or retires trading agents from this data" pipeline. This entry only
  prepares durable inputs for it.
- Invariant: `news_headlines` is never truncated by the daily cycle, only topped up. A row older than the
  retention window is purged at most once per IST year. A display feed is never blank while any row exists:
  it falls back to the latest rows and is marked stale. Two different stories are never merged by the
  fingerprint or Jaccard check. `MarketOutlook` gets at most one Gemini generation per IST day, and only from
  the background cycle, never from a live request.
  Tests: `backend/tests/test_news_daily_reset.py`, `backend/tests/test_market_news_shared_generation.py`,
  `backend/tests/test_market_outlook.py`.

## Things to Avoid

- Don't mock broker API calls — `@for_all_accounts` and singleton behave differently
- Don't commit `secrets.yaml` — gitignored; SSH-edit `/opt/ramboq*` on server
- Don't add branch filters to `hooks.json` — routing in `dispatch.sh`
- Don't use `2>>&1` in systemd — use `2>&1` (>> causes bash syntax errors)
- Always `chown www-data -R` after server ops: `/opt/ramboq*/.git /opt/ramboq*/.log`
- Weekends hardcoded closed — use `market_special_sessions` table for exceptions
- Don't try to run main API without conn-service when `RAMBOQ_USE_CONN_SERVICE=1` — 
  service startup will fail with socket errors
- Don't use `httpx` for outbound ntfy.sh calls from the prod server — server resolves
  ntfy.sh to IPv6 first (happy-eyeballs) and FCM push delivery silently fails despite
  HTTP 200. Use `urllib.request` which picks IPv4 (first in `getaddrinfo`). See
  `send_ntfy_alert()` in `backend/shared/helpers/alert_utils.py`.
- Adapter-side diagnostics in `backend/brokers/` (`[MARGIN-RAW-DHAN]` in `dhan.py`,
  `[MARGIN-RAW-GROWW]` in `groww.py`) run inside `ramboq_conn`, not `ramboq_api`. Dev pushes never
  restart `ramboq_conn` ([`webhook/deploy.sh`](webhook/deploy.sh#L226-L233): `CONN_TOUCHED` is
  prod-only and dev shares the prod UDS), so those lines do NOT appear on dev until a prod deploy
  that touches `backend/brokers/`. This applies to any `backend/brokers/` change, logging included.
  For a dev-visible raw margin response, use `[MARGIN-RAW-API]`: it is logged from `run_preflight`
  ([`actions_preflight.py:1151`](backend/api/algo/actions_preflight.py#L1151)) in the API process
  and fires on dev immediately.

---

## Critical math guards

**Expiry-devolvement daily_book backfill (2026-11-28; commits `a14ea8037`, `b83be7dee`, `7f47e4349`)** — A delayed
pass backfills MCX devolved-future `daily_book` rows that land after the EOD snapshot.
- **Schedule.** `_ds_tick_expiry_devolve_backfill()` ([background.py:4456](backend/api/background.py#L4456)), about 30 min after MCX close; one-per-session marker `task_markers.expiry_devolve_backfill_date` ([background.py:4424](backend/api/background.py#L4424)).
- **Candidates and gap diff.** Pure DB reads `_edb_query_mcx_positions_rows()` ([daily_snapshot.py:1744](backend/api/algo/daily_snapshot.py#L1744)) and `_edb_mcx_expiring_accounts()` ([:1942](backend/api/algo/daily_snapshot.py#L1942)); a broker fetch only when an account holds an MCX option expiring that session. Gap at [:2047](backend/api/algo/daily_snapshot.py#L2047), after the fetch at [:2040](backend/api/algo/daily_snapshot.py#L2040).
- **Reuses the account's EOD stamp.** `_edb_existing_captured_at_for_account()` ([:1881](backend/api/algo/daily_snapshot.py#L1881)) feeds `_upsert_rows(..., captured_at=...)` ([:2071](backend/api/algo/daily_snapshot.py#L2071)); a fresh `now()` would make the backfill the sole "latest batch" and hide the account's other positions. No existing batch: skip with WARNING ([:2063-2070](backend/api/algo/daily_snapshot.py#L2063)). The stamp helper reads valid batches only, `ltp IS NOT NULL AND ltp > 0` ([:1935-1936](backend/api/algo/daily_snapshot.py#L1935)).
- **Session-anchored tick.** Gate rows via `_effective_gate_rows_for_date("MCX", session_day)` ([background.py:4507-4512](backend/api/background.py#L4507)), not today-anchored, so a Friday session isn't silently skipped after midnight.
- **Gap detection matches readers.** `_edb_existing_symbols_for_account()` ([:1766](backend/api/algo/daily_snapshot.py#L1766)) counts a symbol as existing only if its `captured_at` is the account's max valid-batch stamp ([:1858-1868](backend/api/algo/daily_snapshot.py#L1858)) AND `ltp IS NULL OR ltp > 0` ([:1875](backend/api/algo/daily_snapshot.py#L1875)). Two simpler shapes were rejected in review ([:1799-1829](backend/api/algo/daily_snapshot.py#L1799)).
- **Alert.** A backfilled write logs at ERROR ([:2088-2095](backend/api/algo/daily_snapshot.py#L2088)), reaching `ERROR_AGENT` as action-required.
- **Known residual, open.** A flat (qty=0) row with `ltp=0` reads as missing and can be rewritten through the inherited `_upsert_rows` design, re-triggering the ERROR at [:2088](backend/api/algo/daily_snapshot.py#L2088). Narrow in practice.
- Invariant: a backfilled row carries the account's own EOD stamp. A symbol counts as captured only when
  the readers would deliver it.

Full incident history: CLAUDE_HISTORY.md.

**Expiry auto-close — string-vs-date and exchange-gate bugs fixed and confirmed live on prod (2026-11-27 → 2026-11-29)** — The two defects this entry used to describe as "NOT yet functional" are both fixed:
- **Fixed: exchange gate read unset keys** (commit `bfaf48109`). `_exchange_gate_passes()` ([actions.py:135](backend/api/algo/actions.py#L135)) read flat `nse_open`/`mcx_open`, which `run_cycle` stores only under `context["segment_flags"]`; it now prefers `segment_flags` with fallback ([actions.py:163-188](backend/api/algo/actions.py#L163); root-cause note [agent_engine.py:918-930](backend/api/algo/agent_engine.py#L918)).
- **Fixed: string-vs-date expiry compare** (commit `ec22dde7e`). `OptionPosition.expiry` ([expiry.py:122](backend/api/algo/expiry.py#L122)) was assigned from `inst.get("expiry")` ([expiry.py:566](backend/api/algo/expiry.py#L566)), which arrives as a JSON string in conn-service mode, so `p.expiry == today` ([expiry.py:833](backend/api/algo/expiry.py#L833)) was always False and `scan_positions()` found zero expiring positions. Both confirmed live on prod.
- **But a SEPARATE date-approximation bug (D1) meant the condition gates and the real scan could still disagree on which day is the real expiry day for MCX/NFO** — fixed in commit `9e3bac549`. See the dedicated "Expiry condition gates must resolve the REAL instrument expiry, never the parser's approximation (D1)" entry below for the full defect and fix.

Full incident history: CLAUDE_HISTORY.md.

**Expiry condition gates must resolve the REAL instrument expiry, never the parser's approximation (D1, 2026-11-29; commit `9e3bac549`)** — `_is_exchange_expiring_exactly_today()` ([metric_is_expiry_preclose_alert_window.py](backend/api/algo/grammar_tokens/metric_is_expiry_preclose_alert_window.py)) and `_scope_positions_expiring_today()` ([scope_positions_expiring_today.py](backend/api/algo/grammar_tokens/scope_positions_expiring_today.py)) decided "is this symbol expiring today" by comparing `ctx.now` against `parse_tradingsymbol(sym)['expiry']` — the parser's own best-effort monthly-expiry GUESS (documented as "best-effort for monthly" in that function's own docstring, `derivatives.py:parse_tradingsymbol`). `ExpiryEngine.scan_positions()` ([expiry.py:945](backend/api/algo/expiry.py#L945)) filters on the REAL instrument expiry read from the instruments cache. The two routinely disagree for MCX options whose real expiry doesn't fall on the parser's assumed weekday (confirmed case: GOLD's real December 2026 option expiry is 2026-12-31; the parser's `_last_friday(2026, 12)` approximation is 2026-12-25) — so the pre-close alert, the auto-close action and the morning preview (all three gate on `_is_exchange_expiring_exactly_today()`/`_expiry_preclose_exchanges()`) and the MCX/NFO risk alerts (both feed off `_scope_positions_expiring_today()`) could open their condition on a day the real scan finds nothing, while the real expiry day itself got a different, wrong answer from the approximation.
- **Fix.** Both resolvers now call `_real_expiry_date_for_symbol(symbol)` (new shared helper, [grammar.py](backend/api/algo/grammar.py), placed next to `_parsed_or_none` for the same "shared helper imported by all" reason) FIRST, falling back to the parser's approximate `parsed['expiry']` only on a genuine cache miss (cold instruments cache, or a purged/delisted contract). The helper reuses the exact same O(1), pure, never-fetches-or-blocks lookup mechanism `expiry.py:_mcx_devolvement_future_symbol` already uses — `cache.peek_stale("instruments")` + `_instrument_index(items).get(sym)` — never a second, independently-reimplemented lookup.
- **Propagation.** The morning-preview window (`metric_is_expiry_morning_preview_window.py`) and the auto-close action's own narrowing (`actions_live.py:_action_live_expiry_auto_close` via `_expiry_preclose_exchanges`) both call `_is_exchange_expiring_exactly_today()`/`_expiry_preclose_exchanges()` directly, so the fix reaches them with no further edit. `scope_positions_expiring_today_nfo.py` and `scope_positions_expiring_today_mcx_unhedged.py` both call `_scope_positions_expiring_today()` as their first step, so they inherit the fix the same way.
- **Why the existing tests missed this.** The pre-fix test suites built `ctx.now`/the synthetic row's expiry FROM THE SAME PARSER (`parse_tradingsymbol`) the resolver itself used, so a parser-approximation bug could never surface — the test and the code under test shared the same wrong answer. The regression test below builds its fixture from the REAL, independently-confirmed instrument expiry instead.
- Tests: [test_expiry_preclose_real_expiry_divergence.py](backend/tests/test_expiry_preclose_real_expiry_divergence.py) (the real-vs-approximate GOLD Dec-31/Dec-25 divergence case, both resolvers, both directions, plus the cold-cache fallback).
- Invariant: a condition-gate resolver deciding "is this symbol expiring today" must resolve the SAME real
  per-contract expiry `ExpiryEngine.scan_positions()` itself filters on — never `parse_tradingsymbol()`'s
  approximate monthly-expiry guess alone. The approximation is a fallback for a genuine cache miss only,
  never the primary source of truth for a real-money expiry-day decision.

Full incident history: CLAUDE_HISTORY.md.

**Auto-close a short option at 90% of premium captured (2026-11-08)** — `exit-tp-short-option-90` fires `close_position`
once `short_option_gain_from_entry_pct >= 90`. Because the agent has `require_release=True`, `_dispatch_live_action`
(`actions.py`) stages a HELD `AlgoOrder` (`HoldCategory.AGENT_CLOSE`) with an action-required alert instead of placing the order.
The hold auto-releases after `release_timeout_minutes` (5) unless cancelled first; release re-verifies the live position.
- **Status: DEACTIVATED on prod and dev pending review of its first live firing (2026-11-27).** The seed still ships
  `"status": "active"` ([agent_engine.py:3802](backend/api/algo/agent_engine.py#L3802)), but `seed_agents()` force-syncs `status`
  only for "Ships INACTIVE" descriptions ([agent_engine.py:4421-4426](backend/api/algo/agent_engine.py#L4421)), so a restart does
  not re-arm it. Re-enable only after reviewing the first real fire, including its staged hold and rich-alert enrichment.
- **Mechanics.**
  - Fan-out scope `positions.any_symbol`; `_latch_key` keys on `tradingsymbol` too. The condition is one leaf
    (`short_option_gain_from_entry_pct`, `e7563522`), avoiding the `all[]` cross-join gap.
  - **Open gap, deliberately unfixed:** `agent_evaluator._eval_all`'s cross-row join recognises only `'acct'`/`'und'`, so an
    `all[]` of two leaves over `positions.any_symbol` can carry a leg through on account alone (pinned by
    `TestSpikeAAndCrossJoinBlindSpot` in `test_sprint1_autoclose_foundation.py`). Fixing `_eval_all` was out of scope.
  - `_dispatch_live_action` intercepts only when `agent.require_release is True` (never truthiness), before the real handler,
    live branch only. `require_release`/`release_timeout_minutes` are absent from `update_agent`'s PUT and
    `_AI_REFINE_WRITABLE_FIELDS`: only creation or a direct DB/admin action can set them.
  - Operator-cancel suppression `_al_agent_close_recently_cancelled_this_session` (`status == 'CANCELLED' AND broker_order_id == ''`,
    session-scoped via `expiry_freeze.session_date_of`); lookup failures fail toward staging.
  - Auto-release scan `background.py:_task_agent_close_auto_release` → `release_held_order` (`2421034e`). Kill switch is
    `agent.status != 'inactive'`, not `== 'active'`: a fired persistent agent sits in `'cooldown'`.
  - Seed: `cooldown_minutes: 0` (agent-level cooldown would block a second leg); `trade_mode: "live"` explicit;
    `_ae_build_agent_row` reads `require_release`; restart sync is one-directional (False→True, `_ae_sync_require_release_fail_safe`).
  - Rich-alert enrichment `_v2_exit_tp_short_option_enrichment` is additive and conditional ("if staged"); one fire produces two
    alerts by design (this one plus `_al_send_agent_close_hold_alert`).
  - `$row` binding is a documented exception in `test_agent_action_fanout.py` (scoped by slug).
  - Tests: `test_sprint1_autoclose_foundation.py`, `test_agent_action_fanout.py`.
- Invariant: a `close_position` fired by a `require_release=True` agent never reaches the broker
  without first being staged as a HELD row for operator review; the hold auto-releases on its own
  schedule, re-verifying the live position, unless explicitly cancelled first. Across all 4 sprints,
  zero changes touched `template_attach.py` or any Bracket/GTT code path (confirmed via
  `git diff --name-only <pre-plan-base>..HEAD`).

Full incident history: CLAUDE_HISTORY.md.

**Part C — `expiry-day-itm-auto-close` release, netting and CANCEL_FAILED re-verification (2026-11-23)** —
Follow-up to the 90% entry above: this agent also covers `EXPIRY_CLOSE`, not only `AGENT_CLOSE`.
- **Fixed P0: the action never closed anything.** `_al_expiry_context_shim` ([actions_live.py]) and
  `_v2_expiry_context_shim` ([agent_engine.py]) omitted `.now`, so `_scope_positions_expiring_today()` silently
  failed every row. Both now read `context["now"]`.
- **`EXPIRY_CLOSE` holds get a real `auto_release_at`.** `ExpiryEngine.close_positions()` accepts `release_policy`
  (`{"after_min": 30, "floor_tier": "high"}`, passed by `_action_live_expiry_auto_close`). `_task_agent_close_auto_release`
  (`background.py`) sweeps `{"agent_close", "expiry_close"}` via `_agent_close_auto_release_sweep_once(now=...)` and checks
  `result.get("ok")`. A HELD row with no `agent_id` is never staged. `_task_expiry_check` no longer calls `engine.run()`;
  the real close is owned by `expiry-day-itm-auto-close`.
- **Netted-residual release.** `position_matches` checks sign and magnitude, not gross equality, because an expiry hold's
  `quantity` is the netting residual (`abs(pos.residual_qty)`).
- **MCX netting partner.** Current rule: the earliest listed future whose own expiry is on or after the option's
  (see "MCX option-to-future resolution" below; the earlier "same contract month" wording is superseded). `_future_matches_option_devolvement()`
  filters `futs` per group to that contract.
  - **NTM legs are never used to net away risk**, from either side of a pair. Checked symmetrically in `_best_opt_partner`.
    Carve-out: `_exp_opt_same_contract` (identical strike and type) still nets. `_best_fut_partner` refuses an NTM option outright.
- **`CANCEL_FAILED` no longer blocks forever.** `_exp_leg_in_flight_this_session` still blocks on `HELD`/`OPEN`. When every
  unresolved row from the session is `CANCEL_FAILED`, `_exp_verify_cancel_failed_leg()` re-checks broker truth
  (`get_broker_order_truth`/`apply_order_truth`). Terminal → no longer blocking. Still resting with no active chase, or truth
  unavailable → stays blocking and alerts (action-required, `bypass_gates=True`, deduped per row for the process lifetime).
- **Fixed 2026-11-24 (audit finding #1).** A cancelled (not released) EXPIRY_CLOSE HELD row now goes through
  `_al_agent_close_recently_cancelled_this_session()` (reusing the AGENT_CLOSE mechanism, `expiry.py:1434-1457`) before
  re-staging, so it no longer blindly reappears at the next re-scan. Residual: this check is not product-aware
  (unlike its sibling in-flight check two lines above it, which is) — cancelling one product's (e.g. NRML) leg can
  silently suppress re-staging a different product's (e.g. MIS) leg of the same symbol/side for the rest of the
  session, with only a `logger.info` line and no alert (`actions_live.py` cancel-suppression SQL filter has no
  `product` column match). Narrow, not yet fixed.
- **`chase_tiers.py` extracted** as a zero-import tier table, so `order_hold.py:_floor_minutes_for_tier()` reads the same
  table as `orders_helpers.py:_live_chase_config()` without pulling litestar/msgspec into its import graph.
- Tests: `test_expiry_close_release_part_c.py`, `test_expiry_close_release_e2e.py` (real condition → real action → real staging
  and sweep → real `release_held_order()`; only the broker boundary and `chase_order()` mocked), `test_order_release.py`, `test_expiry_logic.py`.
- Invariant: an `EXPIRY_CLOSE` hold always gets a real, resolved `auto_release_at` or is refused at
  stage time — never silently persisted with no deadline. A release's position check accepts a
  partially-netted residual, never only an exact gross-quantity match. An MCX netting partner must
  be the SPECIFIC contract the option would actually devolve into — *amended 2026-11-28: this is
  the earliest listed future with expiry on/after the option's own, NOT always the same contract
  month — see "MCX option-to-future resolution unified on one real rule" below* — and an NTM leg is
  never used to net away risk from either side of a pair.

Full incident history: CLAUDE_HISTORY.md.

**MCX option-to-future resolution — one shared rule (2026-11-28)** — An MCX option's underlying/devolvement future is the
EARLIEST listed future for the same root whose own expiry is on or after the option's real expiry. This equals "same month"
for every verified monthly-cycle commodity (CRUDEOIL, CRUDEOILM, NATURALGAS, NATGASMINI, COPPER, ZINC, MCXBULLDEX). It differs for
GOLD/GOLDM/SILVER/SILVERM, whose futures trade on a wider cycle (a December GOLD option devolves into the February future). No
commodity name is special-cased. Evidence: a live instruments-cache sweep (17,260 MCX option contracts) and put-call parity on
live GOLD/SILVER quotes. The prior "same contract month" rule (Part C) was wrong for these four roots.
- **Shared core and callers.** `resolve_mcx_option_underlying_future(root, option_expiry, items)` in [derivatives.py] is the pure rule, over `_mcx_futures_by_root_index()`. It is never fed `parse_tradingsymbol()`'s approximate "last Friday" expiry (CRUDEOIL's approximate 2026-12-25 vs real 2026-12-18 would roll wrongly). Every caller first resolves the option's real expiry via an exact instrument-cache lookup. Callers: `lookup_future_for_option`/`_resolve_monthly_option_future` (MCX branch; a row miss falls through to naive same-month), `option_underlying_quote_key`/`_mcx_nearest_future_symbol(option_symbol=)`, `expiry._mcx_devolvement_future_symbol` (reads the real expiry via non-blocking `cache.peek_stale("instruments")`), `expiry._future_matches_option_devolvement` (exact-string compare). `lookup_mcx_future_for_expiry` ([options_helpers.py]) is deliberately unchanged (already correct). The NSE/NFO branch is untouched.
- **Netting fails closed.** A farthest-listed fallback is never a netting partner (`target.x < option.x` check). `_mcx_devolvement_future_symbol` fails closed on a cold instruments cache; `_action_live_expiry_auto_close` ([actions_live.py]) prewarms `derivatives._load_instruments_items()` before `scan_positions()`. `classify_from_context()`'s approximate `OptionPosition.expiry` is never trusted for this decision.
- **Cache identity.** `_instrument_index`/`_mcx_futures_by_root_index` honour a hit only when `entry[0] is items`, since a bare `id(items)` can be reused and serve a stale index.
- **Propagation.** `positions.py` `_compute_greeks` sets `row.underlying_ltp` from `option_underlying_quote_key`, so GOLD/GOLDM/SILVER Greeks, IV and spot anchors move by the real futures basis (about ₹2,100 on GOLD). This is the fix taking effect.
- **Open residuals (flagged, not fixed):**
  - Per-root `spot_prices` (`background.py:_bg_build_underlying_keys`, `paper.py:_paper_register_underlying`, read by `expiry.classify_from_context()`) can now collide across two held months of the same root. The live auto-close path is unaffected. Operator decision needed (key by `(root, month)` or read each row's own `underlying_ltp`).
  - `_commodity_spot_4b` walk-forward fallback ([options_helpers.py]) can quote the naive same-month symbol, which for GOLD/GOLDM/SILVER/SILVERM can be a real but wrong contract.
  - `/analytics` and `/strategy-analytics` ([options.py]) approximate-expiry fallback could roll a verified-monthly root past its real future. Pre-existing.
  - Frontend: `pageLoad.js:resolveAnchorPollSpot()` month-token match falls through to the first candidate for mixed-month GOLD/GOLDM/SILVER/SILVERM baskets — unrelated to, and not fixed by, the display-consistency fix below (that fix is downstream of this one, not a duplicate).
- **Fixed 2026-12-02 — display consistency across every underlying-spot surface.** The residual above about the frontend not knowing each leg's resolved contract is closed: `PositionRow.underlying_anchor_contract` ([schemas.py](backend/api/schemas.py)) carries the resolved futures tradingsymbol (e.g. `"GOLD27FEBFUT"`) `underlying_ltp` was priced against, stamped alongside it in `_enrich_position_greeks` ([positions.py](backend/api/routes/positions.py)) from the SAME `option_underlying_quote_key()` call — MCX-option rows only, `None` whenever `underlying_ltp` is. The real anchor is now also ticker-subscribed: durably every cycle via `_add_mcx_spot_anchors()` ([background.py](backend/api/background.py), a plain subscription pair, never into the virtual-root `aliases` dict), and as a request-path backstop via `_subscribe_mcx_anchor_contracts_nowait()` ([positions.py](backend/api/routes/positions.py), live path only).
  - **Frontend.** `payoffSpot`'s own live-tick-first tier chain (live tick on anchor → `strategy.spot` → front-month) is extracted into `resolveAnchorContractSpot()` ([resolveUnderlying.js](frontend/src/lib/data/resolveUnderlying.js)), reused by every surface instead of each one independently falling back to front-month. `resolveUnderlyingSpotTriple()` (the single function already feeding both the Legs-grid underlying-anchor row and the Snapshot row) now prefers a held position's real anchor via `pickHeldAnchorContract()`/`resolveDisplayUnderlyingTs()`. `underlyingSpotStore.svelte.js`'s `getUnderlyingSpot()`/`pickUnderlyingSpot()` (NavStrip, Pulse) and `pulseLoad.js`'s `collectUnderlyings()` (an independent same-month heuristic with the identical bug class) get the same fix. A root with no held position is unaffected — front-month fallback preserved exactly.
  - Tests: `test_positions_snapshot_enrichment.py`, `test_background_spot_anchors.py`, `resolveUnderlying.test.js`, `expiryPnl.test.js`, `pulseLoad.test.js`, `derivatives_payoff_legs_anchor_contract_parity.spec.js` (end-to-end: Payoff overlay spot and Legs anchor-row LTP both read the real anchor tick, not front-month).
  - Invariant: every surface displaying an MCX commodity's underlying spot for a HELD position reads the SAME real settlement-anchor contract the Payoff chart's own pricing already uses — never an independently-derived front-month guess. Only an unheld/browsing-only root (no position) still shows front-month, which remains correct there (no anchor to prefer).
- Tests: `test_mcx_bimonthly_option_underlying_spot_key.py`, `test_mcx_option_future_resolver_unification.py`,
  `test_expiry_close_release_part_c.py`, `test_options_spot.py`, `test_expiry_logic.py`; `backend/tests/conftest.py` `_reset_mcx_instrument_indexes` autouse fixture.
- Invariant: an MCX option's real underlying/devolvement future is resolved by ONE shared function,
  from real listed instrument data, never from an approximate symbol-derived date and never from a
  hardcoded commodity-name list. Whenever the option's own row is listed and a real future genuinely
  qualifies, all three resolvers — the async quote/pricing path, the sync quote-key path, and the
  sync netting path (used by both `scan_positions()` and `classify_from_context()`) — agree on
  IDENTITY. This is narrower than "always agree": on a cold instruments cache, an option no longer
  listed, or no future actually qualifying, the two quote-facing paths degrade to a best-effort
  naive-same-month answer (by design — some answer beats none for a display/pricing fallback) while
  the netting path fails closed to no-match (by design — a real-money decision must never accept a
  guess). These degraded answers can differ from each other by design; that is not a bug.

Full incident history: CLAUDE_HISTORY.md.

**Positions loss guard — grouped alert body (2026-11-06; commits `f38db207`, `dc9969c7`)** — The `loss-positions-total`
day_val floor (−₹100,000), drawdown-gated rate leaves and 45-min cooldown from this entry are SUPERSEDED for
`loss-positions-total` by the 2026-11-28 theoretical redesign below. The co-firing leaf grouping below is still live.
- **Grouped alert body.** `_ae_group_alert_rows()` ([agent_engine.py:1633](backend/api/algo/agent_engine.py#L1633)) groups rows built in
  `_v2_send_rich_alert` ([:1832](backend/api/algo/agent_engine.py#L1832)) by `(section, scope)` before `_tg_alert_body`
  ([alert_utils.py:1891](backend/shared/helpers/alert_utils.py#L1891)) and `_email_alert_body` ([alert_utils.py:1982](backend/shared/helpers/alert_utils.py#L1982)).
  A merged value shows only when every member agrees; otherwise a bare `xN` count, with per-leaf values via
  `_tg_rule_line(show_own_pnl=...)` ([alert_utils.py:1823](backend/shared/helpers/alert_utils.py#L1823)). Single-leaf alerts render unchanged.
  ntfy's 3× urgent repeat is untouched.
- **Removed.** The guard-alert `extra` account masking in `_fire_guard_alert()` ([template_attach.py:257](backend/api/algo/template_attach.py#L257)) went with Bracket/Template/GTT (T3.1, 2026-11).
- Tests: `backend/tests/test_loss_positions_total_drawdown_gate.py` (retired scenario classes; migration helper still valid), `backend/tests/test_alert_row_grouping.py`. No test file named `test_fire_guard_alert_extra_masking.py` exists.
- Superseded-logic pointers, kept for reference: `_LOSS_AGENTS` `loss-positions-total` [agent_engine.py:2316](backend/api/algo/agent_engine.py#L2316); `day_pct` margin basis [grammar.py:696](backend/api/algo/grammar.py#L696); drawdown gate [agent_engine.py:2332-2341](backend/api/algo/agent_engine.py#L2332); `metric_max_drawdown_pnl.py` (grammar_tokens); migration [agent_engine.py:2980](backend/api/algo/agent_engine.py#L2980), [:2966](backend/api/algo/agent_engine.py#L2966), [:3045](backend/api/algo/agent_engine.py#L3045); `_fire_guard_alert()` masking at [template_attach.py:296](backend/api/algo/template_attach.py#L296) (removed).
- Invariant: a critical loss guard never treats a rate-of-change move as noise unless the book is up and
  has not given back a meaningful amount from its session peak. A grouped alert never shows one merged
  number unless its members agree. A structured `extra` value that carries an account is masked at its
  producer.

Full incident history: CLAUDE_HISTORY.md.

**Per-underlying divergence alert is SIGNED (2026-11-26)** — `loss-positions-underlying-divergence` (slug kept) uses
`underlying_loss_divergence_signed` ([grammar_tokens/metric_underlying_loss_divergence_signed.py](backend/api/algo/grammar_tokens/metric_underlying_loss_divergence_signed.py)),
`market − theoretical`; only the adverse (negative) direction fires. Condition:
`all[underlying_loss_divergence_signed<=-100000, any[pnl_rate_abs<=-10000, pnl_rate_pct<=-0.25]]`. The theoretical leg uses the
frozen-vol Black-Scholes/Black-76 reprice, so theta/vega bleed is covered. A raw intrinsic-value rate was rejected: it reads flat on short-premium books bleeding theta.
- **Cooldown.** `cooldown_minutes=0` on the agent. The agent-level cooldown gate had silenced one underlying's breach while another was cooling down; per-underlying ~30-min dedup applies via `_v2_apply_escalation_gate`. Migration `_ae_sync_divergence_cooldown()`. Test `TestFixDCrossUnderlyingCooldownSilencing` in `backend/tests/test_underlying_loss_divergence_tokens.py`.
- **Known open, not corrected.** The YAML description ([agent_grammar.yaml:638](backend/config/grammars/agent_grammar.yaml#L638)), a docstring in [agent_evaluator.py:575](backend/api/algo/agent_evaluator.py#L575) and `metric_underlying_loss_divergence_signed.py` (line 6) still mention the removed unsigned `underlying_loss_divergence`. `_AE_CONTENT_MATCHED_COND_MIGRATIONS` ([agent_engine.py:4087](backend/api/algo/agent_engine.py#L4087)) keeps its pre-redesign literal intentionally.
- **Expiry risk alerts.** `expiry-nfo-risk-alert`/`expiry-mcx-risk-alert` cooldown is 240 min, with per-leg enrichment `_v2_expiry_risk_alert_enrichment()` ([agent_engine.py](backend/api/algo/agent_engine.py)) grouped by real expiry date.
- Invariant: a direction-aware ("toward/away from X") redesign of a rate-of-change alert must
  reuse a metric that already accounts for time-value/theta decay (the Greeks-model-predicted
  path), never a raw spot-only intrinsic-value re-derivation — the latter is structurally blind to
  decay bleed. An agent-level cooldown gate must never be the only noise control on a fan-out
  (per-underlying/per-account) scope; `cooldown_minutes=0` plus the per-leaf escalation gate's own
  fallback is the correct shape whenever one key's fire must not silence a different key's breach.

Full incident history: CLAUDE_HISTORY.md.

**`loss-positions-total` — pure F&O theoretical loss, three leaves (2026-11-28; SHIPS INACTIVE)** — The guard no longer reads
market P&L. Equity-only books never fire it, by design (operator-approved tradeoff; `TestEquityOnlyBookNeverFires` in
[test_loss_positions_total_theoretical_redesign.py](backend/tests/test_loss_positions_total_theoretical_redesign.py)). Every leaf
comes from the frozen-vol Black-Scholes/Black-76 reprice, not spot-only intrinsic value.
- **Leaf 1 `theoretical_total_loss`** is since-ENTRY, a LEVEL: `Σ live_qty × (model_price_now − avg_cost)`, threshold −200000.
- **Leaf 2 `theo_total_rate_abs`/`theo_total_rate_pct`** is a rate, gated on leaf 1 having crossed:
  `all[theoretical_total_loss<=-200000, any[theo_total_rate_abs<=-6000, theo_total_rate_pct<=-0.25]]`. A recovering rate cannot satisfy `<=`.
- **Leaf 3 `theoretical_daily_loss`** is a DELTA since this morning's frozen baseline (`alert_state['underlying_theo_baseline']`).
- **Shared walk.** Leaves 1 and 3 share `grammar._underlying_theo_legs_since_baseline_and_entry` / `_theo_leg_since_baseline_and_entry`. A
  missing, NaN or non-positive `average_price` makes only leaf 1 unavailable for that underlying, never `avg_cost=0`. Leaf 1 scales by the
  LIVE qty via the per-unit delta, so partial closes and adds are handled. Leaf 3 keeps the baseline's frozen qty.
- **Leaf 2 history.** `agent_engine._update_portfolio_theo_total_history` feeds the `PORTFOLIO_THEO_TOTAL_RATE_KEY` bucket each tick (wrapped in try/except).
  A composition guard clears it on any trade (`_portfolio_theo_total_composition()`) or any underlying availability flip (`grammar._portfolio_theoretical_contributing_underlyings()`).
- **Known limits and open flags.**
  - Ships INACTIVE on prod and dev. The migration does not force-sync `status`.
  - Leaf 1 RE-FIRES on the first tick of every new session while the book stays past −200000, because the latch is wiped at rollover. Within one session, a repeat fire after the 45-min cooldown needs the value to move a further |threshold| (200000) worse, i.e. about −400000 (`_v2_leaf_should_fire`, [agent_engine.py:181](backend/api/algo/agent_engine.py#L181)). Open: a separate backend fix to this escalation step was in flight and had not landed when this was written; re-check this sentence if it lands.
  - Leaf 1 starts each session near today's mark-to-market and diverges from market only as spot and time move with σ frozen.
  - Leaf 2 is blind for about 15 minutes after any trade (`windowed_rate()` needs ≥3 samples over ≥80% of the window).
  - Frozen σ cannot see vega moves. A pure IV-spike loss fires nothing (`TestFrozenSigmaCannotSeeVegaMoves`).
  - Unfixed pre-existing gap in `underlying_theoretical_loss`/`underlying_loss_divergence_signed`: a qty=0 leg makes the whole underlying None (`TestUnderlyingTheoreticalLossQtyZeroLegGapConfirmed`). The new walk does not inherit it.
  - Thresholds: leaf 1 −200000, leaf 2 −6000 / −0.25 (rate, gated on leaf 1), leaf 3 `theoretical_daily_loss` −100000. All may need operator tuning against real theoretical values.
- **History writer and composition guard.** `agent_engine._update_portfolio_theo_total_history` is the leaf 2 writer
  (see above). `_theo_safe_qty()` guards NaN quantities so a malformed row never aborts other agents' ticks.
- **Render.** `_THEORETICAL_LOSS_METRICS` shows the metric's own value and suppresses the market "by und:"/"rate:" enrichment.
  `_v2_dedup_exact_matches()` (applied at `_cycle_evaluate_agent`) collapses the leaf-1 duplicate that leaf 2's gate produces. Matches are keyed
  on `tradingsymbol` too, so a genuine per-row fan-out keeps every leg; matches with no `'metric'` key are never deduped.
- **Migration.** `_AE_CONTENT_MATCHED_COND_MIGRATIONS["loss-positions-total"]` ([agent_engine.py](backend/api/algo/agent_engine.py))
  upgrades a row still at the drawdown-gated shape. `_ae_sync_loss_positions_total_description()` syncs the stale description, slug-scoped.
  `status` is never force-synced. The ancient pre-drawdown migration (`_ae_is_stale_loss_positions_total_cond`) is unchanged.
- **Skip policy.** A leg's reprice failure makes its WHOLE underlying unavailable, never a partial sum. A gapped underlying is skipped, not zero-filled, when summing the total.
- Tests: [test_loss_positions_total_theoretical_redesign.py](backend/tests/test_loss_positions_total_theoretical_redesign.py),
  `test_loss_agents.py`, `test_agent_action_fanout.py`, `test_baseline_gap_loss_guard_blind_spot.py`, `test_loss_positions_total_drawdown_gate.py` (migration helper only).
- Invariant: this guard never reads market P&L (`day_change_val`/`pnl`/`day_change_percentage`)
  again. Every leaf's value is a frozen-vol theoretical reprice or a rate of one. A gapped
  underlying is skipped, never zero-filled, and a single bad leg takes down only its own
  underlying, never the whole portfolio sum. A missing/invalid `average_price` is never coerced
  to a fabricated loss. The composition guard that protects leaf 2's rate window must never raise
  on malformed input — a bad row is excluded, not a reason to abort every other agent's tick.

Full incident history: CLAUDE_HISTORY.md.

**Fan-out actions (`cancel_all_orders`, `chase_close_positions`) scope by role/user as well as account (2026-10-31)** —
`scope` gained `role`/`user`, restricted to `role='trader'` (the only role with a per-user `assigned_accounts` list; `_FIRM_WIDE_ROLES` in `rbac.py`).
A non-trader role or user raises `ValueError`. An empty resolution narrows to zero accounts (the trader fail-safe). Single-target actions are out of scope.
- Resolvers `_al_resolve_scope_accounts()`, `_al_accounts_for_trader_role()`, `_al_accounts_for_trader_user()` ([actions_live.py](backend/api/algo/actions_live.py)).
  `_al_positions_filter()` treats an explicit empty iterable as "no accounts", never "keep everything". Exposed on `POST /api/orders/cancel-all`.
- **Open, deliberate:** not extended to the paper/sim mirrors `_live_positions_in_scope` / `_sim_positions_in_scope` (live-only).
- Tests: `test_action_scope_role_user_2026_10_31.py`.
- Invariant: omitting role/user entirely is a complete no-op — every already-saved agent using
  `scope='total'`/`'account'` behaves identically to before this change.

Full incident history: CLAUDE_HISTORY.md.

**Every alert shows paper/sim/replay mode explicitly; live stays silent (2026-10-31)** — `dispatch_payload()`
([alert_utils.py]) derives the `[SIM]`/`[REPLAY]` tag, word prefix and warning banner from `sim_mode`/`replay_mode`, so callers pass only
the two booleans. Live (both False, no explicit `mode_tag`) resolves to `''` everywhere. `_agent_execution_mode_tag(agent, *, sim_mode, replay_mode)`
([agent_engine.py]) precedence is replay > sim > paper > live. The `send_summary` DSL action threads both flags; the cron-driven summary never passes them.
- Tests: `test_alert_mode_labeling.py`, `grammar_tokens/test_action_send_summary.py`.
- Invariant: a caller that knows its own `sim_mode`/`replay_mode` gets a correct tag/banner for free
  by passing them to `dispatch_payload()` — it must never need to pre-compute the bracket text
  itself unless it has agent-specific information (the paper case) that the base dispatcher lacks.

Full incident history: CLAUDE_HISTORY.md.

**`diagnose_live_failure`'s margin re-check describes what it observed, never a root cause (2026-10-31)** — The post-failure
`basket_order_margins` re-check runs after a race window, so it cannot tell a transient shortfall that has since recovered from a permission issue.
The message states the observation and appends Kite's original `kite_error` text ([actions_preflight.py](backend/api/algo/actions_preflight.py) `diagnose_live_failure()`).
Test: `test_diagnose_live_failure_message.py`. Invariant: a diagnostic that runs after a race-prone window
must describe what it observed, never assert a specific root cause it cannot actually distinguish from
the alternative.

**MCX underlying-spot future keys off the FUTURE's own expiry, never the paired option's (2026-10-15)** — `_matched_or_roll()`
([derivatives.py]) no longer rolls the future when the paired option's own expiry has passed; it returns the matched future whenever
its own expiry is still ahead (`inst.x > today_iso`, itself superseded by the next entry). Test:
`backend/tests/test_options_spot.py:test_option_on_its_own_expiry_day_does_not_roll_past_a_still_live_future`.

**MCX virtual-root / underlying-spot future stays current through its own entire expiry day (2026-10-16)** — One helper,
`is_mcx_future_still_current(expiry_iso, now_ist=None)` in [expiry_freeze.py](backend/api/algo/expiry_freeze.py), is used by
`symbol_resolver.list_active_futures()` (feeds `background.py:_add_mcx_spot_anchors()`, `resolve_symbol()`, `lookup_mcx_front_month_future()`,
watchlist and symbols MCX lookups), `derivatives._matched_or_roll()` (MCX-only, so NSE/NFO keep their plain compare) and
`derivatives.lookup_mcx_future_for_expiry()`. `_next_nse_future()` (NSE/NFO) is untouched.
(The superseded `inst.x > today_iso` compare is historical; see CLAUDE_HISTORY.md.)
- Tests: `test_root_next_resolver.py`, `test_options_spot.py`, `test_near_month_rollover.py`
  (`test_mcx_on_its_own_expiry_day_stays_on_jun`, `test_derivatives_front_month_on_its_own_expiry_day_stays_on_jun`).
- Invariant: an MCX future is "current" for virtual-root/underlying-spot
purposes through its own entire expiry day and the whole closed overnight window (23:31→08:00
IST); it rolls to the next listed contract only once the next trading day's 08:00 IST open has
passed — never at the bare calendar-date boundary.

**MCX base-metal futures kept in live positions on their real expiry day (2026-10-23; commit `a2f21798`)** —
`is_live_row_past_freeze_window()` ([expiry_freeze.py:425](backend/api/algo/expiry_freeze.py#L425)) used the approximate last-Thursday expiry,
which dropped held COPPER, ZINC, LEAD, ALUMINIUM and NICKEL futures from `/api/positions` on their real expiry day.
`_mcx_future_real_expiry()` ([expiry_freeze.py:363](backend/api/algo/expiry_freeze.py#L363)) reads the real expiry from the instruments cache
and falls back to the approximation only on a cache miss.
- **Open residual:** `expiry_if_closed_on_own_expiry_day()` (closed-hours sweep) still uses the approximation.
- Invariant: a held MCX future is never dropped from the live fetch on its own expiry day. The real
  expiry date, not a calendar approximation, governs that decision.

**MCX front-month parity in the frontend (2026-10-23; commit `5c56af5a`)** — `findNearestFuture()` ([instruments.js:479](frontend/src/lib/data/instruments.js#L479))
and `seedRootMapFromInstruments()` (`frontend/src/lib/data/rootOf.js`) use `isMcxFutureStillCurrent()` ([dateFormat.js:131](frontend/src/lib/dateFormat.js#L131))
for MCX rows, matching the backend's weekend-aware rule. NFO and CDS keep the bare-midnight compare.
- **Open residual:** there is no client-side holiday calendar, so a holiday immediately after an MCX expiry is a known gap.
- Invariant: frontend and backend agree on which MCX contract is front-month at every instant,
  except during the holiday residual above.

Full incident history: CLAUDE_HISTORY.md.

**MCX DST-aware non-agri close time — 23:30 while US DST is active, 23:55 in US winter; resolved, never hardcoded (2026-11-21; live on dev, prod pending)** — MCX non-agri commodity evening close (CRUDEOIL, NATURALGAS, GOLD, SILVER, COPPER, etc.) is 23:30 IST during US DST and 23:55 IST otherwise. `mcx_non_agri_close_time(date_)` ([derivatives.py](backend/api/algo/derivatives.py)) resolves it from the real US Eastern DST transition via `zoneinfo`; it replaces the old year-round flat `(23, 30)` hardcode.
- **Call sites.** `options.py` (`/analytics`, `/strategy-analytics`, `/chain-snapshot`); `expiry.py` (`ExpiryEngine._compute_theta`, `_parse_segment_close_times` via `resolve_dst_aware_sessions`). Shared helper `close_time_for_exchange()` ([date_time_utils.py:265](backend/shared/helpers/date_time_utils.py#L265)) is used by [derivatives.py:1087](backend/api/algo/derivatives.py#L1087), [agent_engine.py:616](backend/api/algo/agent_engine.py#L616), [grammar.py:489](backend/api/algo/grammar.py#L489), [actions_paper.py:93](backend/api/algo/actions_paper.py#L93), [metric_days_until_expiry.py:18](backend/api/algo/grammar_tokens/metric_days_until_expiry.py#L18) and [scope_positions_expiring_today.py:36](backend/api/algo/grammar_tokens/scope_positions_expiring_today.py#L36). `order_hold_gate._CLOSE_HM` removed ([order_hold_gate.py:185](backend/api/algo/order_hold_gate.py#L185)).
- **Order-placement gate.** `resolve_dst_aware_sessions(seg_cfg, today)` ([date_time_utils.py](backend/shared/helpers/date_time_utils.py)) swaps the commodity segment's evening-close entry for the resolved value and leaves other segments untouched. Used by `_segment_is_open()` and `_ae_segment_flags()` (`agent_engine.py`). Fails safe to the raw static list on resolver error. `closed_hours_or_broker()` needed no change; it reads the DB row through `exchange_clock.is_any_segment_open()`.
- **DB calendar and ticker stop.** The `exchange_schedule` MCX row (`gate='MCX', date IS NULL, session_name='regular'`) is read by `resolve_mcx_gate_bounds()` ([calendar_gate.py](backend/brokers/service/calendar_gate.py)), `exchange_clock._effective_gate_rows("MCX")` ([exchange_clock.py](backend/api/helpers/exchange_clock.py)) and `_ds_tick_mcx_stop()` (`backend/api/background.py`). Self-maintaining daily sync `_sync_mcx_dst_close_time_coro()` ([broker_apis.py](backend/brokers/broker_apis.py)) UPDATEs only `source='system'` rows, wired into the `if exch == "MCX":` block of `_task_holiday_refresh()` (`backend/api/background.py`), inside its own try/except.
- **Midnight-wrap fixes (`exchange_clock.py`).** The winter close-snapshot trigger (`close_time + 15 min`) wrapped to 00:10, and the weekday filter then checked the wrong session day. Fixed with additive primitives `_row_matches_date`, `_effective_gate_rows_for_date`, `_effective_snapshot_day_offset` and `_anchor_snapshot_datetime`; `sessions_with_snapshot_time_now()` and `is_market_active_for_prev_close()` check today's and yesterday's session. Also fixed: `_sg_recover_mcx_snapshot()` (takes full `now: datetime`, with an explicit upper bound `[anchor_dt, datetime.combine(today + 1 day, time(2,0)))`) and `_run_nav_compute_once()` (`target` clamped to `dtime(23, 59)` on a midnight-wrapping day). `_ds_tick_mcx_stop()` and `_sg_recover_mcx_close()` (close + 1 min) are unaffected.
- **Ticker window.** `_ticker_window_end(today)` (`background.py`) prefers the DB close time, then `mcx_non_agri_close_time(today)`, then `dtime(23, 30)`. Used by `get_ticker_calendar_status()`, `_ds_tick_ticker_restart()`, `_sg_recover_ticker_connect()`, and the `_snapshot_stop_ticker()` reason text (display only).
- **Other fixes.** `GET /api/options/chain-snapshot` never passed `close_time=` for MCX underlyings (wrong by 8+ h every day); now resolved. `expiry.py` `_compute_theta` and `_parse_segment_close_times()` (now routes through `resolve_dst_aware_sessions`, with a `today` param). `market_lifecycle.py:_enumerate_exchanges(today)` now routes through `resolve_dst_aware_sessions()` (amended 2026-11-26, commit `28034b4e`), after a winter night fired `mcx:close` 24 min early.
- **Frontend.** `resolveExpiryCloseDateTime(expiryIso, isMcx)` ([mcxCloseTime.js:163](frontend/src/lib/data/mcxCloseTime.js#L163)), called from [OptionChainTab.svelte:328](frontend/src/lib/order/OptionChainTab.svelte#L328). The flat `MCX_CLOSE_MIN` constant is removed; [mcxCloseTime.test.js](frontend/src/lib/__tests__/data/mcxCloseTime.test.js) pins its absence.
- **Open residuals.** (1) `calendar_gate.py` `_MCX_GATE_DEFAULT_CLOSE = time(23, 30)` is a flat fallback, used only when the `exchange_schedule` read fails. (2) `_session_guard()` resolves `mcx_rows` via the today-anchored `_effective_gate_rows("MCX")`, so a Saturday 00:15 restart recovering Friday's session gets empty `mcx_rows`. This is pre-existing and independent of DST.
- **Deploy state.** The code and the `exchange_schedule` sync are confirmed live on dev (`close_time 23:55`). Prod is pending the operator's explicit "deploy". The Invariant below says "confirmed live on both dev and prod", which predates this prod-pending state. It is kept verbatim and flagged here.
- Tests: `test_mcx_non_agri_close_time.py`, `test_options_mcx_dst_close_time_wiring.py`, `test_mcx_dst_close_time_sync.py`, `test_exchange_clock_mcx_winter_snapshot_gap.py`, `test_session_guard_mcx_winter_snapshot.py`, `test_nav_compute_trigger_time.py::TestWinterWrapBugConfirmedNotFixed`, `test_chain_snapshot_mcx_close_time.py`, `test_order_gate_mcx_dst_aware.py`, `test_expiry_mcx_dst_residual.py`, `test_ticker_window_mcx_dst_aware.py`, `test_market_lifecycle.py`, `test_market_cycle_tokens.py`. Pre-existing suites kept green: `test_exchange_clock.py`, `test_exchange_clock_market_day.py`, `test_exchange_schedule.py`, `test_holiday_snapshot_cutoff.py`, `test_session_guard.py`, `test_background_triggers.py`, `test_background_helpers.py`, `backend/tests/broker/test_prev_close_fix.py`.
- Full incident history and per-fix detail: CLAUDE_HISTORY.md.
- Invariant: within `options.py`'s `/analytics`, `/strategy-analytics` and `/chain-snapshot`, within
  the `exchange_schedule` DB row (now self-maintaining and confirmed live on both dev and prod),
  within the YAML-driven order-placement gate (`_segment_is_open()`/`_ae_segment_flags()`, via
  `resolve_dst_aware_sessions()`), within `expiry.py`'s `_compute_theta()` and
  `_parse_segment_close_times()`, and within `background.py`'s ticker connectivity window
  (`_ticker_window_end()`, feeding `get_ticker_calendar_status()`, `_ds_tick_ticker_restart()` and
  `_sg_recover_ticker_connect()`, plus the display-only `_snapshot_stop_ticker()` reason string),
  MCX's non-agri close time is resolved from the real US DST calendar — never a flat hardcoded
  value. A cross-midnight snapshot/settlement trigger inside `exchange_clock.py`,
  `_sg_recover_mcx_snapshot`, and `_run_nav_compute_once` is always resolved against its OWN
  trading session's calendar date (or same-day-clamped, for NAV), via an absolute datetime
  comparison — never a bare time-of-day compared against "now"'s real-clock weekday. This
  invariant does NOT yet hold codebase-wide outside those surfaces — see the residual bullets above
  for every other site still on the old flat value.

- **Amended 2026-11-26 — `market_lifecycle.py` read the raw YAML session list.** `market_lifecycle.py:_enumerate_exchanges(today=None)` now routes through `resolve_dst_aware_sessions()` (commit `28034b4e`); before, a winter-night `mcx:close` fired 24 min early and nulled the EOD batch. Tests: `test_enumerate_exchanges_mcx_close_is_dst_aware_winter`, `test_enumerate_exchanges_mcx_close_is_dst_aware_summer`, `test_enumerate_exchanges_defaults_today_to_now_ist`, `test_exchange_is_open_mcx_stays_open_past_old_static_close_in_winter`. Full history: CLAUDE_HISTORY.md.
- Invariant: every reader of `market_segments` that decides MCX's close time — including a transition/event-dispatch module, not only a pure "is it open" gate — must resolve through `resolve_dst_aware_sessions()`. A module that re-derives its own copy of `hours_end` from the YAML segment dict, even once, can silently drift from the DST-resolved value the rest of the system now uses.

**F&O order qty convention** — API now accepts LOTS as input for instruments with 
`lot_size > 1`. `backend/api/routes/orders_place.py:_ticket_validate_input` converts 
lots → contracts (`contracts = lots × lot_size`) at the request boundary. G2 (5-lot cap, 
MCX 20-lot cap) checks against lots directly. Frontend sends `_lots` for F&O; raw qty 
for equity. Applies to `/api/orders/ticket`, `/api/orders/basket`, and preview routes.

**Option qty vs lot_size** — Kite ships MCX intraday fields in lots, NSE in contracts. 
Double-check every multiplication. Has caused multi-lakh P&L distortion + 20× over-orders.

**REMOVED — GTT template-layer translate_qty (2026-07 → 2026-11).** The Bracket/Template/GTT attach path converted qty per leg before `place_gtt`. Generic lesson: a broker `place_*` call does not auto-translate contracts to lots, so every qty-bearing call must go through `broker.translate_qty` first — full history: CLAUDE_HISTORY.md.

**G1 guards on close paths** — Ticket handler: G1 (LOT_MULTIPLE) removed from `_ticket_enforce_lot_and_fat_finger` after the lots-convention refactor, since `lots × lot_size` is a valid multiple by construction. Remaining G1 defense: the `_arm_take_profit` live path has an inline G1 guard before `broker.place_order` (no `run_preflight` — G2 skipped). G2 (FAT_FINGER_5_LOT_CAP) is bypassed via `intent="close"`. A blocked close writes a REJECTED AlgoOrder + alert; the chase loop uses `continue` so other positions proceed. The 50-lot adapter ceiling in `kite.py:place_order` is bypassed when `intent="close"`; it only guards new open orders. The GTT-layer G1 clause was removed with the Bracket/Template/GTT system — full history: CLAUDE_HISTORY.md.

**REMOVED — G1 pre-check in the GTT template layer (2026-11).** Removed with the Bracket/Template/GTT system — full history: CLAUDE_HISTORY.md.

**Verified-intent propagation — a claimed `intent="close"` is verified once and propagated (2026-09-27).** `_verify_close_intent` ([orders_place.py](backend/api/routes/orders_place.py)) checks sign and magnitude against the real broker position. Its result is written back to `data.intent` in `_ticket_enforce_lot_and_fat_finger`, so every downstream guard reads the verified value. `/basket` had the same bypass, fixed per F&O leg via `_leg_verified_intent` in [orders_basket.py](backend/api/routes/orders_basket.py). A cold-cache lot-size failure is now a per-leg `BasketLegResult(status="error")` rather than an aborted batch, and any non-ok preflight result rejects only its own leg. The lot-cap literals are single-sourced as `MCX_MAX_LOTS` / `FO_FAT_FINGER_LOT_CAP` in [actions_preflight.py](backend/api/algo/actions_preflight.py) (`_preflight_validate_lots`). Chain orders go through `/ticket` and are covered. Full history: CLAUDE_HISTORY.md.
Invariant: a claimed `intent="close"` must be verified ONCE and propagated, never re-read raw downstream.

**Cross-reference — margin-gate close exemption (2026-10-20):** `_preflight_emit_margin_blocker` ([actions_preflight.py:518](backend/api/algo/actions_preflight.py#L518)) re-runs `_verify_close_intent` inside the shared gate. Step 0 of `run_preflight` (the G2 bypass) still reads the raw `order["intent"]`, which is safe because live callers pass verified or position-derived values. See the Dhan/Groww entry below.

**Dhan/Groww margin-shortfall gate was structurally inert; close exemption and log-only default (2026-10-20).** `_preflight_leg_required` ([actions_preflight.py:272](backend/api/algo/actions_preflight.py#L272)) read only Kite's nested shape, so Dhan/Groww's flat margin dict always gave `required=0` and the gate never fired. Fixed: a flat top-level `total` is parsed; a missing field is `None`, never `0.0` (`_dhan_num_or_none`, `_gf_or_none`); a basket with any `None` leg is `None` overall. Groww's SDK takes a batch signature `(segment, orders)`, so `basket_order_margins` ([groww.py:1131](backend/brokers/adapters/groww.py#L1131)) makes one call per order. Dhan's flat shape: [dhan.py:1297](backend/brokers/adapters/dhan.py#L1297).
- **Close exemption.** `_preflight_emit_margin_blocker` ([actions_preflight.py:518](backend/api/algo/actions_preflight.py#L518)) is the only place a MARGIN_SHORTFALL or INSUFFICIENT_FUNDS blocker is appended. For Dhan/Groww only, it re-runs `_verify_close_intent` ([orders_place.py:484](backend/api/routes/orders_place.py#L484)); a verified close skips the block, and a verification error fails closed. Kite is excluded (`basket_order_margins` nets closes itself).
- **Settings.** `_preflight_margin_policy` ([actions_preflight.py:476](backend/api/algo/actions_preflight.py#L476)) reads `preflight.enforce_margin_dhan` and `preflight.enforce_margin_groww` ([settings.py:696](backend/shared/helpers/settings.py#L696), [:703](backend/shared/helpers/settings.py#L703)). Both **default `False`** (log-only: `diag["margin_would_block"]` and a `[PREFLIGHT] margin gate LOG-ONLY` WARNING). Flip on `/admin/settings`, no deploy. Kite is always enforced.
- **Close-path defaults.** `_parse_broker_call_fields` ([actions_preflight.py:999](backend/api/algo/actions_preflight.py#L999)) defaults a missing side to BUY and product to NRML. `_action_live_close_position` and `_chase_build_tasks` ([actions_live.py](backend/api/algo/actions_live.py)) now pass the real side and product (`_fetch_net_position_product`, [orders_place.py:434](backend/api/routes/orders_place.py#L434)); NaN products are guarded too.
- **Naked margin preview matches enforcement (still live).** The ticket margin preview sends no `paired_legs`, matching submit-time enforcement exactly — see `OrderTicket.svelte:2008`, `:2099` and `SymbolPanel.svelte:1253`. `/preflight` still accepts `paired_legs` ([orders.py:1403-1408](backend/api/routes/orders.py#L1403)) for read-only API callers, but only as an informational netted verdict, never a placement gate.
- **Generic lessons from removed Bracket/Template/GTT sub-bullets.** A `RemoteBroker` override that forwards to conn_service must not fail closed on a transport or whitelist failure while conn_service's upgrade is deploy-coupled to a later prod push; the safe default is the pre-existing no-op ([remote_broker.py:256](backend/brokers/client/remote_broker.py#L256)). A display must never disagree with enforcement, and enforcement is never loosened to match a display.
- Test: `test_dhan_groww_margin_shape.py::test_basket_order_margins_calls_real_batch_signature` (uses `create_autospec(GrowwAPI)`, because a bare mock accepts any kwargs, which is how the signature bug went unnoticed).
- Status: Dhan's parser fix is live-confirmed; Groww's margin numbers are not yet live-confirmed (they need a prod deploy for conn_service). Full history: CLAUDE_HISTORY.md.
- Invariant: an absent margin field is `None`, never `0`. A margin gate that reads `0` for missing data is not a gate. Dhan/Groww stay log-only until the operator flips the setting after confirming real numbers via the `[MARGIN-RAW-DHAN]` / `[MARGIN-RAW-GROWW]` lines (see Things to Avoid for why those land late on dev).

**Lot/contract oversize guards (2026-09-24, commit f5db7765)** — Seven lot-vs-contract normalization bugs (C1–C7) across chase, scale-out, stop ratchet and modify paths were fixed. Rules:
- **Chase cumulative fills.** `chase_order()` keeps one `cumulative_filled` counter across cancel-and-replace attempts; `_ch_capture_late_fill()` folds any fill that raced the cancel before the replacement is sized.
- **`_exchange_contracts_to_wire` raises** `ValueError` on sub-lot or non-multiple MCX/NCO qty rather than flooring. Callers must pass a clean lot multiple. The shared checks live in `_validate_exchange_qty_multiple` ([base.py](backend/brokers/base.py)); `GrowwBroker.translate_qty` ([groww.py](backend/brokers/adapters/groww.py)) calls it explicitly, because Groww sends contracts on the wire.
- **G1 lot-multiple applies uniformly.** The MCX/NCO skip is gone from `actions_preflight.py`; positions are converted to contracts first (`broker_apis.py:_annotate_lot_size`).
- **Restart recovery converts both sides.** `_recover_chase_already_filled()` reverse-translates `quantity` and `filled_quantity` via `_ch_reverse_translate_mcx_filled()` (gated by `_MCX_LOTS_CONVENTION_BROKERS`).
- **Never replace an order without verifying the cancel.** `_ch_capture_late_fill` returns `cancel_confirmed` (fail-safe False). `_ch_cancel_and_capture` aborts the chase (CRITICAL + urgent ntfy) when `remaining_qty > 0` and the cancel is unconfirmed. `_ch_exhaust_max_attempts` ([chase.py:2265](backend/api/algo/chase.py#L2265)) and `_ch_abort_stuck` ([chase.py:3156](backend/api/algo/chase.py#L3156)) record FILLED when a final read shows `cumulative_filled == quantity`. The abort writes `CANCEL_FAILED`, never `REJECTED`.
- **Admin modify-order uses the same conversion.** `OrdersController.modify_order` ([orders.py](backend/api/routes/orders.py)) resolves exchange and symbol from the AlgoOrder row (`actions_live.py:_al_modify_fetch_order_meta`), then runs the G1 check and `broker.translate_qty()` (`actions_live.py:_al_modify_resolve_qty`), failing closed (400) on resolution failure.
- Invariant (derived from the entry's rules): a broker payload carries a clean lot multiple in the broker's wire unit, and any adapter that does not convert must still validate. Full history, including the removed `modify_gtt` ceiling: CLAUDE_HISTORY.md.

**REMOVED — Template attach paper/sim mode gate (2026-09-30).** A templated fill in paper, sim or replay mode must never reach the broker-placing attach path. Generic lesson: a safety-critical `mode` kwarg stays required with no default, so a forgotten argument fails with TypeError rather than silently taking the live branch — full history: CLAUDE_HISTORY.md.

**REMOVED — Template and bracket attach hardening (2026-10-23).** Nine fixes to the attach path covered in-lock retry re-checks, persist-failure holds, scale-out OCO pairing, the override-only close gate, and validation. Generic lesson: a side effect that cannot be recorded after an external placement must hold and alert, never be silently retried into a duplicate — full history: CLAUDE_HISTORY.md.

**REMOVED — Template 5 TP order type (2026-11-02).** A template's exit order type was corrected in its mirrored table only after the live path proved to read the other copy. Generic lesson: when a config value is mirrored in two tables and the live path reads only one, an edit to the other copy silently has no effect, so check both — full history: CLAUDE_HISTORY.md.

**Operator-facing hold text reads "Pending", across every hold category, not just the now-removed template-exit one (2026-11-02).** The "Held"→"Pending" rename (`order_hold_gate.py:151,161,170`, `OrderCard.svelte:214-221`, `HeldOrdersCard.svelte:76-87`, `OrderBook.svelte:535`) applies to EXPIRY_CLOSE and AGENT_CLOSE holds today; TEMPLATE_EXIT was the original trigger but is gone with Bracket/Template/GTT. Invariant: operator-facing hold text reads "Pending". The DB kind stays `held`. Known gap, not fixed: `HeldOrdersCard`'s own header and `aria-label` still say "Held orders". Full history: CLAUDE_HISTORY.md.

**REMOVED — Template-exit hold toast (2026-11-02).** A held exit showed a "Pending" toast instead of a failed-attach toast. Generic lesson: a held-pending-release state must never be reported as a failed attempt — full history: CLAUDE_HISTORY.md.

**REMOVED — Basket per-order template-exit hold override (2026-11-02).** Basket legs carried a per-order hold value that the ticket route already threaded — full history: CLAUDE_HISTORY.md.

**Held Orders card lists every hold category, not just template-exit (2026-11-02; test: `test_held_orders_template_exit_visibility.py`).** The list query — `or_(status=="HELD", hold_json.isnot(None))`, [`orders_held.py:21-23`](backend/api/routes/orders_held.py#L21) — already includes a hold whose parent stays FILLED (not only `status='HELD'`). Before investigating a "held order missing from the card" report, check this `or_` clause first; the template-exit trigger this was originally built for is gone, the query and its coverage of EXPIRY_CLOSE/AGENT_CLOSE holds is not. Full history: CLAUDE_HISTORY.md.

**REMOVED — Chain template scope and remembered preference (2026-09-30).** Scope resolution on Chain moved to the focused leg, and an explicit in-session choice overrides a remembered UI preference. Generic lesson: a remembered preference must never override an explicit choice made in the current session — full history: CLAUDE_HISTORY.md.

**Fill bookkeeping completeness — filled_quantity and the FILLED status vocabulary (2026-09-30, commit b8bd1b7b).** Postback and reconcile writers set `filled_quantity` on every transition to FILLED, copied from the row's own contracts `quantity` (never the broker's lot-denominated filled qty). Writers: `_rco_apply_fill_price` ([orders.py:198](backend/api/routes/orders.py#L198)), `_rco_stamp_fill_price` (orders.py:1124), `_rco_reconcile_apply_target` (orders.py:1251), `_pb_apply_status_to_row` ([orders_postback.py:475](backend/api/routes/orders_postback.py#L475)), `_sync_apply_row_status` (orders_postback.py:134), and chase.py's Dhan/Groww writer. OrderBook and LogPanel treat `COMPLETE` and `FILLED` as filled. Full history: CLAUDE_HISTORY.md.
Invariant: filled_quantity must be written whenever a row transitions to FILLED, copied from the row's own contracts quantity, and status-display predicates must recognize both broker (COMPLETE) and algo (FILLED) vocabulary. (The original wing-order/`attached_gtts_json` clause of this invariant is moot — that column and the Retry-attach route it fed were removed with Bracket/Template/GTT, T3.1, 2026-11.)

**Post-fill position freshness (2026-09-30, commit b8bd1b7b).** The post-fill refresh busts both the raw broker cache and the 30s route cache (`invalidate("positions")`, `invalidate("holdings")`, [orders.py:633-634](backend/api/routes/orders.py#L633)), and threads an explicit `force_refresh` through to conn_service's `/internal/positions?force=1`. A routine TTL-expiry auto-force must not also force the conn-service hop; only an explicit `force_refresh=True` does.
Invariant: post-fill position refresh must invalidate both raw broker-cache and route-level cache, and must thread an explicit force-refresh flag through the conn-service to bust its own TTL; TTL-expiry auto-forces must not compound with conn-service forces.

**Session-anchor bug — Day P&L baseline query (2026-09, commit 93689676).** The closed-hours baseline cutoff derives the 08:00 IST session boundary from the batch's own `captured_at`, never from the wall-clock `date` column, via `_SESSION_ANCHOR_CUTOFF_TS_SQL` in [positions.py](backend/api/routes/positions.py). Test: `backend/tests/test_positions_snapshot_session_anchor.py`.
Invariant: session boundary is always derived from the batch's own `captured_at`, never the wall-clock `date` column. Full incident history: CLAUDE_HISTORY.md.

**Payoff chart Exp P&L basis (C1, 2026-09)** — The Exp P&L value shown on the Payoff chart next to the expiry marker is priced at `payoffSpot` (anchor-contract basis), not `liveSpot`, so the number and the marker agree. The Legs-grid TOTAL row keeps reading `liveSpot` (`_legsExpPnlTotal`) by design. NSE underlyings tick live via the Tier-1b fallback. **Future work MUST NOT revert this to liveSpot** — the visual disagreement between marker and number (if it were to happen) is a user-facing defect. Invariant: chart value = marker position visually, always. Full history: CLAUDE_HISTORY.md.

**Dart-vs-number second computation, fixed (2026-10-23).** A local per-leg Exp P&L sum (`_chartExpPnlAtSpot`) diverged from the backend curve for multi-month MCX baskets, calendar spreads and futures legs, and is deleted. `OptionsPayoff.svelte` now renders `fmtMoney(curveAtSpot.expiry_value)`, the same value that draws the dart. Test: `frontend/e2e/derivatives_payoff_dart_number_parity.spec.js`. Chart value = marker position, always, now enforced structurally (one value, one reader). Full history: CLAUDE_HISTORY.md.

**Exp P&L session-boundary fix (2026-09-27, commit 8b47be7b)** — `isExpiredHeldContract()` in [expiryPnl.js](frontend/src/lib/data/expiryPnl.js) compares a held F&O leg's expiry against `tradingSessionDateIST()` (08:00 IST boundary), not `todayIST()`, so every Exp P&L consumer stays theoretical mark-to-spot through the overnight window.
Invariant: Exp P&L session boundary is always derived from the trading-session-date convention, matching `_SESSION_ANCHOR_CUTOFF_TS_SQL` and the Day P&L / nav rules elsewhere in CLAUDE.md. Full history: CLAUDE_HISTORY.md.

**Derivatives frontend parity (2026-10-23; commits `79c0ca77`, `7111bbe1`, `33b66acf`).** Three views that disagreed with the backend rule were aligned: expired-leg checks in [pageLoad.js](frontend/src/lib/derivatives/pageLoad.js) use `tradingSessionDateIST()` (08:00 boundary); `rollupByUnderlying` and `perRootReduce` in [derivativesMath.js](frontend/src/lib/data/derivativesMath.js) use `isFOSymbol()`, so equity tickers ending in CE or PE are not read as options; and TDAY-at-spot anchors to the backend curve via `resolveAnchorPollSpot()` ([pageLoad.js:251](frontend/src/lib/derivatives/pageLoad.js#L251)), keyed on contract month. Full history: CLAUDE_HISTORY.md.
- Invariant: the derivatives views agree on one session boundary, one F&O classifier, and one anchor contract.

**Pre-open LTP pinning — last_price = prev_close until each row's own segment opens (2026-10-22, commit `0538f0a7`).** Broker connectivity (08:00–23:31 IST) is wider than segment trading, so pre-open LTP could move a row before its local book opened. Real open times: NSE 09:15, MCX 09:00 ([backend_config.yaml](backend/config/backend_config.yaml); MCX/TRD/068/2026). The pin:
- **Predicate and prewarm.** `is_segment_pending_open(exchange, now)` ([snapshot_gate.py](backend/api/helpers/snapshot_gate.py)) is fail-open. `prewarm_pending_open_segments()` awaits the special-sessions cache first.
- **Pin.** Positions: `_resolve_pending_open_exchanges` and `_pin_pending_open_rows` ([positions.py](backend/api/routes/positions.py)), running after `apply_day_change_backstop`. Holdings: `_pin_pending_open_holdings` ([holdings.py](backend/api/routes/holdings.py)). Call sites: the perf poller in [background.py](backend/api/background.py) and the live-session NAV fallback in [auth.py](backend/api/routes/auth.py). Upstream prev_close comes from `daily_book.ltp` (`_override_stale_close_from_snapshot`, `_override_stale_close_for_holdings`).
- **Pinned values.** `last_price = prev_close`; `unrealised = (prev_close − avg_price) × qty`; `pnl = realised + unrealised`; day change fields `= 0`; `price_source = 'pending_open'`. `nav.js:baseDayPnlForPosition` needs no change.
- **Shared config.** `market_segments.commodity` open moved and was restored on 2026-10-22 (09:00 final). `_get_segments()` ([background.py](backend/api/background.py)) reads DB hours when the `exchange_clock` cache is warm. The frontend duplicate `MCX_OPEN_MIN` in [marketHours.js](frontend/src/lib/marketHours.js) must change in lockstep with the YAML.
- **Invariant:** last_price never diverges from prev_close until the row's own exchange segment has genuinely opened. The 08:00 system window is NOT the trigger. Full history: CLAUDE_HISTORY.md.

**Market-cycle event tokens — agents can trigger on a segment's open/close state (2026-10-22).** The per-segment flags reach grammar resolvers via `context["segment_flags"]` ([agent_engine.py](backend/api/algo/agent_engine.py#L3464)), `Context.segment_flags` ([agent_engine.py](backend/api/algo/agent_engine.py#L3002), [agent_evaluator.py](backend/api/algo/agent_evaluator.py#L248)) and the dry-run path ([routes/agents.py](backend/api/routes/agents.py#L537)). Tokens are defined in [agent_grammar.yaml](backend/config/grammars/agent_grammar.yaml#L369) and resolved in [grammar.py](backend/api/algo/grammar.py#L573).

| Token | Value |
|---|---|
| `is_mcx_open`, `is_nse_open` | 1.0 while the segment's session is open, else 0.0 |
| `minutes_since_{mcx,nse}_open` | Minutes since today's open; `None` while closed |
| `minutes_until_{mcx,nse}_close` | Minutes to today's close; `None` while closed |
| `minutes_until_{mcx,nse}_open` | `0` once open; `None` after today's close |
| `is_past_holiday_refresh` | 1.0 after `holiday_refresh_time` (default 05:30 IST), else 0.0 |
| `is_past_window_open` | 1.0 after today's 08:00 IST boundary, else 0.0 |

- `is_past_window_open` uses `session_date_of(now) == now.date()` ([expiry_freeze.py](backend/api/algo/expiry_freeze.py)), so 00:00–07:59 counts as the prior session. Known mismatch: the YAML description says "0.0 during the closed overnight window", but 23:31–23:59 reads 1.0. The code is right; the description needs correcting.
- `None`, never a coerced 0, when not applicable; the resolvers gate on the open flag. The 17:00 evening-holiday anchor ([agent_engine.py](backend/api/algo/agent_engine.py#L2464)) no longer requires `is_open`. `is_past_holiday_refresh` tests the clock only.
- Existing agents: `market-preclose-mcx` was retired 2026-10-28, replaced by `market-preclose-mcx-v2` (`minutes_until_mcx_close <= 30`). Tests: [test_market_cycle_tokens.py](backend/tests/test_market_cycle_tokens.py), 32 tests. Full history: CLAUDE_HISTORY.md.
- **Invariant:** a state-change trigger must treat a missing flag as unknown, never as closed or zero. An empty `segment_flags` (event-feed or hand-built `Context`) yields `None` for every token.


**Expiry pre-close alert + auto-close — four exchange-pure agents, final state (2026-10-29; split 2026-11-26; lead times and cooldown 2026-11-22).** Each exchange has one alert and one auto-close: `expiry-day-{mcx,nse}-preclose-alert` (high) and `expiry-day-{mcx,nse}-itm-auto-close` (critical), each `schedule="always"` with one flat boolean leaf. The alert leaf is `is_{mcx,nse}_expiry_preclose_alert_window` (65-min lead) and the close leaf is `..._close_window` (60-min lead), both produced by `_metric_factory_is_expiry_preclose_window_for_exchange(exchange, lead_minutes)` ([metric_is_expiry_preclose_alert_window.py](backend/api/algo/grammar_tokens/metric_is_expiry_preclose_alert_window.py)). The window check uses `_is_exchange_expiring_exactly_today()` (`days_to_expiry < 1.0`), which agrees with `ExpiryEngine.scan_positions()`'s `expiry == today` filter. Cooldown is 30 min on all four, so each re-fires inside its window and re-notifies a newly staged leg. The agents are separate per exchange because the agent-level cooldown would otherwise let one exchange's fire silence the other's.
- **Identification is shared.** The alert render (`_v2_expiry_preclose_alert_section` → `_v2_expiry_exchange_breakdown_or_empty(exchange)`) and the action `_action_live_expiry_auto_close` ([actions_live.py](backend/api/algo/actions_live.py)) both call `ExpiryEngine.scan_positions()`. The action narrows by `params.exchange` and keeps only exchanges inside their own window (`_expiry_preclose_exchanges()`, [actions_live.py:1831](backend/api/algo/actions_live.py#L1831)). MCX gets 4-rule theta-priority netting; NFO closes ITM/NTM legs unconditionally. Wording lists only positions that need closing ([agent_engine.py:1532-1540](backend/api/algo/agent_engine.py#L1532)). A scan failure renders an explicit "position detail unavailable" note, never a blank. For MCX, never say "safe" or "hedged".
- **Double-close guard.** `close_positions()` ([expiry.py](backend/api/algo/expiry.py)) skips a leg via `_exp_leg_in_flight_this_session(account, symbol, exchange, side)` when a current-session AlgoOrder for it is HELD, OPEN or CANCEL_FAILED; lookup errors fail toward skipping. Accepted residual: cancelling a HELD row lets it re-stage at the next re-scan (UX only, never a live order).
- **Safety.** Every close lands as HELD via `expiry_close_held()` (`order_hold_gate.py`, `HoldCategory.EXPIRY_CLOSE`, `DEFAULT_HELD=True`) unless `hold.expiry_close_released` is on (`expiry_close_hold_enabled` on `/admin/settings`, `true` = held). Released closes route through `chase_order(..., intent="close")`. The auto-close specs set `trade_mode: "live"` explicitly (see the entry below).
- **Morning previews.** `expiry-day-{mcx,nse}-morning-preview` (high, cooldown 1320) fire once the exchange's session has been open 5 minutes, via `_v2_expiry_morning_preview(context, exchange)` (`is_{mcx,nse}_expiry_morning_preview_window`, [metric_is_expiry_morning_preview_window.py](backend/api/algo/grammar_tokens/metric_is_expiry_morning_preview_window.py)), framed "Tentative — priced at today's opening LTP". Two agents, because `_cycle_in_cooldown` gates per agent, not per leaf.
- **Co-located suppression.** The risk alerts and `market-preclose-nonmcx` yield inside the pre-close window (see the risk-alert entry below).
- **Follow-up outside code.** `algo.expiry_start_offset_hours` should move from 0.5h to 1.0h on dev and prod so the legacy 09:20 `ExpiryEngine.run()` pass targets the same T-60 moment. Until then a second HELD row for an in-flight leg is possible, because dedup matches `status='HELD'` only.
- Tests: `test_expiry_day_and_preclose_agents.py`, `test_expiry_position_breakdown.py`, `test_expiry_same_window_consolidation.py`, `test_expiry_logic.py`, `test_expiry_close_release_e2e.py`.
- Invariant: a per-exchange pre-close/auto-close agent's own window check must agree with `ExpiryEngine.scan_positions()`'s exact `expiry == today` filter — never a looser lookahead buffer borrowed from a different caller's own, deliberately wider, semantic.
- Invariant (*scope amended 2026-11-12* — holds for the two original agents, not the two risk-alert condition resolvers): alert and auto-close identification can never disagree — they call the identical `ExpiryEngine.scan_positions()`. A root's "unnetted"/"ITM" classification is never duplicated into a second, independent implementation. Full incident history: CLAUDE_HISTORY.md.

**`expiry-day-itm-auto-close` must set `trade_mode: "live"` explicitly (2026-10-31, live incident).** `_ae_build_agent_row()` ([agent_engine.py](backend/api/algo/agent_engine.py)) reads `trade_mode` from the spec only when present. Unset, the agent inherited the system default "paper", so a live fire routed 7 closes to the paper engine and bypassed the HELD safety net. Restart-sync does not force-sync `trade_mode`, so existing rows need a one-time DB fix (recorded in history). Tests: `test_builtin_status_sync_preserves_operator_choice.py::TestBuildAgentRowReadsTradeModeFromSpec`, `test_expiry_day_and_preclose_agents.py::TestExpiryDayItmAutoCloseAgents::test_trade_mode_is_live`.
Invariant: a builtin agent spec that explicitly needs `trade_mode: "live"` to reach its own real safety-gate path (hold-by-default, or any other live-only gate) must say so explicitly in its own spec dict — never rely on the system-wide default, which is paper for every new agent. Full history: CLAUDE_HISTORY.md.

**Expiry risk alerts re-based onto the expiry classifier; three expiry-day alerts de-duplicated in the pre-close window (2026-11-12; window retimed 30→65 min on 2026-11-22, and the preclose/auto-close agents it defers to split into four exchange-pure agents on 2026-11-26 — see the entry above).** The MCX risk alert classifies through `classify_from_context()`, which calls `ExpiryEngine.classify_prepared()` ([expiry.py](backend/api/algo/expiry.py)) on context data with no broker call, so it is safe on the main loop. `scan_positions()` makes broker calls and is used only by the pre-close alert and the auto-close action. The NFO risk alert uses a `qty != 0` filter plus the generic `is_itm`/`is_future` metrics.

| Caller | Path | Classifier |
|---|---|---|
| `expiry-day-{mcx,nse}-preclose-alert` render helper | `agent_engine.py` `_v2_expiry_preclose_alert_section` → `_v2_expiry_exchange_breakdown_or_empty(exchange)` | `scan_positions()`, via `asyncio.to_thread` |
| `expiry-day-{mcx,nse}-itm-auto-close` action | `actions_live.py` `_action_live_expiry_auto_close` ([:1774](backend/api/algo/actions_live.py#L1774)) | `scan_positions()`, via `asyncio.to_thread` ([:1842](backend/api/algo/actions_live.py#L1842)) |
| `expiry-mcx-risk-alert` condition | `grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py` ([:129](backend/api/algo/grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py#L129)) | `classify_from_context()` ([:172](backend/api/algo/grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py#L172)) → `classify_prepared()` |
| `expiry-nfo-risk-alert` condition | `grammar_tokens/scope_positions_expiring_today_nfo.py` ([:52](backend/api/algo/grammar_tokens/scope_positions_expiring_today_nfo.py#L52)) | None. A `qty != 0` filter ([:62-66](backend/api/algo/grammar_tokens/scope_positions_expiring_today_nfo.py#L62)) plus the generic `is_itm`/`is_future` metrics |

- **Same inputs, not the same data.** `scan_positions()` takes MCX spot from the nearest front-month FUT, while `classify_from_context()` reads per-month `ctx.spot_prices`. The NFO scope window is `≤1.5` days-to-expiry, while `scan_positions()` uses `expiry == today`. Agreement holds by definition, not by a parity test. Empirical coverage: `test_expiry_logic.py::test_scan_positions_and_classify_from_context_agree_on_needs_close`; the guts-netting case is resolver-level only, in `test_scope_positions_expiring_today_mcx_unhedged.py`.
- **Residuals, not fixed.** (1) Futures disagree: the engine never uses an expiring future as a `needs_close` candidate, but `expiry-nfo-risk-alert` still fires on `is_future`, and `expiry-mcx-risk-alert`'s description still says "or is a future". (2) A T-1 leg can be classified by the MCX alert that `scan_positions()` would skip, because the MCX scope does not re-filter by `expiry == today`. (3) The DSL `is_unhedged`/`net_qty` columns in `background.py` still use the crude `compute_mcx_ce_pe_net_groups()`; only the scope token has the re-based classifier.
- **Fail loud.** An exception in the MCX resolver logs CRITICAL and returns every currently-expiring MCX row, so the condition triggers rather than returning a false all-clear ([scope_positions_expiring_today_mcx_unhedged.py:182-207](backend/api/algo/grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py#L182)).
- **Same-window consolidation.** Inside the 65-minute pre-close window (retimed from 30 on 2026-11-22, to match the preclose-alert/auto-close agents' own lead time) the alerts yield to the richer pre-close alert. `market-preclose-nonmcx` ([agent_engine.py:3081](backend/api/algo/agent_engine.py#L3081)) is **day-scoped** on `is_nse_expiry_today == 0` ([:3087](backend/api/algo/agent_engine.py#L3087)). `expiry-nfo-risk-alert` ([:2683](backend/api/algo/agent_engine.py#L2683)) and `expiry-mcx-risk-alert` ([:2699](backend/api/algo/agent_engine.py#L2699)) are **window-scoped** on `not{all[is_{exch}_expiry_today == 1, minutes_until_{exch}_close <= 65]}`. `market-preclose-mcx-v2` is deliberately untouched (its own, separate 30-min condition above is unrelated to this suppression window). The one-time migration is `_AE_CONTENT_MATCHED_COND_MIGRATIONS` ([agent_engine.py:3348](backend/api/algo/agent_engine.py#L3348)) via `_ae_apply_content_matched_cond_migration()` ([:3362](backend/api/algo/agent_engine.py#L3362)), which rewrites only the exact prior shape. Tests: `backend/tests/test_expiry_same_window_consolidation.py`.
- *Known residual.* If an operator deactivates an expiry pre-close alert, the risk alerts and `market-preclose-nonmcx` go silent in that window with no fallback. A fallback would need cross-agent state, which was avoided on purpose.
- Invariant: inside its own 65-minute pre-close window, an expiry risk alert is quiet unconditionally. The suppression leaf never checks the pre-close alert, so coverage in that window depends on the pre-close alert being active. Outside the window it fires as before. Full history: CLAUDE_HISTORY.md.

**close_price / ltp invariant — DO NOT CHANGE without explicit operator instruction** —
`prev_close` = previous session's **settlement LTP** (frozen from settlement until next session opens at 08:00 IST). `ltp` ticks live during session, freezes at settlement price at close. Day P&L = `(ltp − prev_close) × qty`.

**Canonical source**: `daily_book.ltp` from the most recent settlement snapshot (`captured_at < 08:00 IST`, DESC per account+symbol). **NOT** Kite's `positions.close_price` (BHAV copy, lags ~8AM next day). **NOT** `COALESCE(daily_book.previous_close, ltp)` — `previous_close` is populated from the same stale Kite API.

Code paths: `_override_stale_close_from_snapshot` (positions.py) and `_override_stale_close_for_holdings` (holdings.py) — both must query `daily_book.ltp` directly (COALESCE→ltp fix completed 2026-09, commit 93689676). Do NOT revert to COALESCE. Full rationale: memory `project_prev_close_architecture`.

**Underlying P.Close/Chg% display scope (2026-09)** — The underlying's own P.Close 
(previous close) and Chg% values displayed in Snapshot header and Payoff chart now use 
the `daily_book.ltp` settlement-snapshot basis, but **ONLY when the underlying itself 
is a held position or futures contract** (a `daily_book` row exists for it). For pure 
indices or unheld front-month futures lacking a `daily_book` entry, the display falls 
back to Kite's `ohlc.close` / `quote.prev_close` explicitly. This scoped decision was 
intentional: `daily_book` is account-keyed per held instrument, so it has no row for 
instruments not in the portfolio. Invariant: never use a held position's `daily_book.ltp` 
for an unrelated underlying that lacks its own position entry.

**Historical pre-2026-09 per-row-type and per-position-type Day P&L reference tables (SUPERSEDED, commit 93689676)** — see CLAUDE_HISTORY.md; superseded by the baseline-diff formula below.

**Holdings sold → P&L splits between holdings and positions — DO NOT CHANGE without explicit operator instruction** —
When a holding is sold (fully or partially), the sold quantity moves to positions as a
CNC row. P&L and day P&L for the sold qty are accounted in **positions only**. Holdings
shows only the **remaining quantity** (`quantity`, not `opening_quantity`).

- Holdings day P&L = `(ltp − prev_close) × quantity` (remaining shares only)
- Holdings `inv_val` = `avg × quantity`, `cur_val` = `ltp × quantity` (remaining only)
- Sold portion day P&L = `(sell_price − prev_close) × sold_qty` — lives in the CNC positions row (Case 2 backstop)
- `opening_quantity` is a reference field only — must NOT be used as the basis for any P&L or value computation
- No sharing or double-counting between holdings and positions surfaces

**Kite close_price stale overnight** — Zerodha updates `close_price` from BHAV copy at ~08:00 IST next trading day; weekends lag until Monday 08:00. Never use `positions.close_price`, `quote.ohlc.close`, or `daily_book.previous_close` as day P&L reference. Use `daily_book.ltp` (settlement snapshot, `captured_at < 08:00 IST`). See memory `project_prev_close_architecture`.

**Day P&L formula + backstop** (SUPERSEDED 2026-09, commit 93689676) — the historical decomposed intraday formula is in CLAUDE_HISTORY.md; superseded by the baseline-diff formula below. Still live: `apply_day_change_backstop()` in `pnl_math.py` is called by `positions.py:_apply_flat_row_hygiene()` for per-position edge-case fixes for diagnostic/snapshot reads only; its day-change values feed no account/symbol rollup or Pulse display.

**Frontend Day P&L SSOT (2026-09 redesign)** — Atomic baseline-diff formula, no branching.

> **Cross-reference (2026-11-28):** a `baseline_stale` row's Day P&L is substituted by
> `baselineGapDayPnlSubstitute` (lifetime `pnl`), not 0. This is an OPEN RISK that needs an operator
> decision. See the "`baselineGapDayPnlSubstitute` — OPEN RISK" entry under the Chase/Draft/Hedge section.

Canonical formula for a single position's day P&L (valid for ALL position states — new entry, 
full exit, partial exit, re-entry, flip):

```
day_pnl = current_total_profit(realised, unrealised) − base_pnl
```

Where:
- `current_total_profit = realised + unrealised` (never a broker's raw `pnl` field directly, 
  to avoid double-counting — except Kite, where native `pnl` is confirmed = realised+unrealised 
  and is used directly)
- `base_pnl` = that position's `current_total_profit` frozen at the most recent trading day's 
  close-reset snapshot (0 if none exists, e.g. position opened today)
- Fallback when realised/unrealised unpopulated: `resolve_realised_unrealised()` trigger 
  (both legs exactly 0) falls back to `pnl` as realised leg — same rule in backend 
  `pnl_math.py`, frontend `nav.js:currentTotalProfit()`, and Polars enrichment

Implementation: `frontend/src/lib/data/nav.js:baseDayPnlForPosition(p)` and vectorised 
variant `currentTotalProfit()` — the sole Day P&L formula (poll-only, §1 redesign; 
`livePositionDayPnl` and its live-tick delta term were removed entirely, not vectorised 
alongside it). **Per-position Day P&L IS still 
displayed** on every position row (Pulse grid, derivatives Legs/Expiry grid, PerformancePage) —
an earlier mid-redesign plan to remove per-row display was reverted by explicit operator
instruction; only the underlying *calculation* changed, not the display. Account-level
rollups (`portfolioStore.byAccount`, pinned MarketPulse summary rows, PositionStrip P slot,
NavStrip) are also shown alongside the per-row values and reconcile with them (both derive
from the same `baseDayPnlForPosition`).

Account-level rollup:
- Sum baseline-diff per account: `Σ baseDayPnlForPosition(row) for rows in account`
- PositionStrip P slot 1 reads total from `portfolioStore.positions.total`; NavStrip same
- Endpoint field: `PositionsResponse.summary` (account-level)
- Backend also computes a symbol-level rollup (`PositionsResponse.symbol_summary`,
  `_build_polars_symbol_summary` in `positions.py`) but no frontend surface currently
  consumes it — the UI wiring for a symbol-rollup grid was built then reverted in the same
  session per the per-row-display reversal above. The field is available for a future UI if
  wanted.

**Historical per-position formulas (pre-2026-09)**: see CLAUDE_HISTORY.md for the two
superseded tables ("Day P&L reference price by row type", "Day P&L formulas by position
type") — both are history-only now, not a section above in this file. The three-case
branchy logic is now replaced by single atomic formula. Incidents 8474a17e (close==ltp guard
removed — formula correct even at session open) and 1769cffc (short position oq check fixed
to `oq !== 0`) informed the current design's simplicity.

**NavStrip Expiry P&L (PE) pill is `—` before first load, not `0` (2026-11-18, commit `6d193ecf`).** `_EMPTY_POSITIONS.total.exp_pnl` ([portfolioStore.svelte.js:572](frontend/src/lib/data/portfolioStore.svelte.js#L572)) is `null`, so a cold-start placeholder never reads as a confirmed-flat book. Guard: `portfolioAggregatesTriggers.test.js`.
Invariant: a pre-load placeholder that renders through a visible money pill is `null`, never `0`. Full history: CLAUDE_HISTORY.md.

**Holdings day P&L — COALESCE bug (FIXED 2026-09).** `_override_stale_close_for_holdings` ([holdings.py](backend/api/routes/holdings.py)) reads `daily_book.ltp` directly, never `COALESCE(daily_book.previous_close, ltp)`, which Kite's stale BHAV copy broke. Per the close_price / ltp invariant above. Full history: CLAUDE_HISTORY.md.

**NAV write-skip / force-write policy (2026-09, commits 89fa495b / 50d8784e / 436549f2).** `write_nav_snapshot()` ([nav.py](backend/api/algo/nav.py)) gates on `snap["understated"]`, not `errors`. An unforced understated write is skipped (`skipped_write: True`) and `_run_nav_compute_once` retries. A forced write (after `target + _NAV_FORCE_GRACE`, a 10-minute constant in [background.py](backend/api/background.py)) proceeds only when no `nav_daily` row exists for that date, and is labelled `[FORCED after retry grace — value UNDERSTATED]`. API: `/api/auth/firm-nav` returns `stale`; `/api/nav/by-account` masks `errors` for non-admin; `POST /api/nav/compute` returns `written: bool`. See the `write_nav_snapshot` docstring (nav.py, lines 937–1007).

**NavStrip "Day Model P&L" (P:2, formerly "Theoretical Day P&L") redesigned — per-request from durable snapshot data, no live-tick dependency, restart-proof (2026-12-02)** — The original design (shipped same-day) cached a background-agent-tick-computed value in a process-memory-only dict (`agent_engine._LIVE_THEO_DAILY_LOSS_CACHE`), fed by an equally in-memory-only baseline (`alert_state['underlying_theo_baseline']`). A backend restart during the closed overnight window wiped both, and nothing could repopulate them until the next live broker tick succeeded (i.e. not until market reopened) — unlike every other NavStrip value, which is computed fresh per request from DB-persisted `daily_book` data.
- **Fix.** `backend/api/routes/positions.py`'s `_enrich_model_day_pnl()` (plus the `_model_*` helpers in the same file) computes a NEW per-row field, `PositionRow.model_day_pnl`, fresh on every request. A sibling field, `PositionRow.model_price`, carries the raw model-derived per-unit price. The baseline (`ltp_base`/`S_base`/σ_base) is resolved from the most recent trading day's close-reset `daily_book` snapshot — the SAME session-boundary convention the regular Day P&L baseline already uses — never from a live-tick-captured value. Reuses `agent_engine._capture_opt_leg_baseline`'s σ-calibration math and `grammar._theo_reprice_opt_leg`/`_theo_reprice_fut_leg` verbatim, just fed durable inputs instead of live-tick-only ones. `_live_theoretical_daily_loss()` and its 4 call sites are removed; `PositionsResponse.theoretical_daily_loss` is kept (schema-only, for `positions_helpers.py`'s unrelated trader-scope masking) but never populated by this route.
- **Frontend.** The per-row field is summed into a NEW derived aggregate, `portfolioAggregates.modelDayPnl` (`portfolioStore.svelte.js`, via `nav.js:sumModelDayPnl()`), replacing the old backend-cache side-channel (`marketDataStores.svelte.js`'s `_theoreticalDailyLoss`/`_publishTheoreticalDailyLoss`/`getTheoreticalDailyLoss`, all removed). `PositionStrip.svelte`'s `_modelDayPnl` reads `portfolioAggregates.modelDayPnl`. Skips a row with a non-numeric value (never zero-fills); returns `null` only when zero rows resolved.
- **Closed-hours anchor correctness.** The baseline is anchored to the snapshot's OWN displayed session (`anchor_ts=resp.as_of`, normalized UTC→IST), never wall-clock "now" — a Friday-afternoon weekend read anchors to Thursday's close, not Friday's, matching the derivatives Payoff chart's own precedent. Repricing "now" (`T_now`/`S_now`) uses real wall-clock time on both the live and closed-hours paths (also matching Payoff) — meaning this field keeps decaying by theta through a closed weekend while the regular Day P&L (P:1) stays frozen. This is the correct Black-Scholes answer, not a bug, but the two values can visibly diverge over a closed weekend — an accepted tradeoff, not yet surfaced with a staleness marker (same class of open question as `baselineGapDayPnlSubstitute` below).
- **New-position guard.** `_model_leg_has_resolved_baseline()` (positions.py) gates on `prev_settlement_pnl is not None and not baseline_stale` (the same signal the existing Day P&L already uses for "genuinely new position") — a position opened mid-session is never priced against a stale/irrelevant broker `prev_close`.
- **Agent-guard feature untouched.** `agent_engine.py`'s `_portfolio_theoretical_loss_daily`/`_underlying_theo_legs_since_baseline_and_entry`/`_capture_leg_theo_baseline`/`_update_underlying_theo_baseline`/`_update_portfolio_theo_total_history` (the SEPARATE `loss-positions-total` agent guard's own leaf-3 metric, which legitimately needs live-tick reactivity) are completely unmodified — zero diff. Do not conflate the two; a future change to one must not assume it affects the other.
- Invariant: a NavStrip/display value must never depend on a process-memory-only cache or a live-tick-only baseline for its CORRECTNESS during closed hours — every display value is computed fresh per request from durably-persisted (`daily_book`) data, the same rule the rest of this codebase's Day P&L architecture already follows. A genuinely different consumer (a real-time agent guard) may legitimately keep a live-tick dependency; the two must stay architecturally and literally separate.
  Tests: `backend/tests/test_positions_model_day_pnl_per_row.py`, `frontend/src/lib/__tests__/data/nav.test.js` (`sumModelDayPnl`).
- **Renamed 2026-12-03.** A later pass renamed the `theoretical_*` identifiers in this entry to `model_*` (`_enrich_model_day_pnl`, `PositionRow.model_day_pnl`/`model_price`, `portfolioAggregates.modelDayPnl`, `sumModelDayPnl`, `test_positions_model_day_pnl_per_row.py`) and relabelled slot 2 from "Theoretical Day P&L" to "Day Model P&L" (slot 1 is "Day Market P&L"). Commit messages from 2026-12-02 still say "theoretical"; they are historical record and are not rewritten. Unchanged on purpose: `PositionsResponse.theoretical_daily_loss` (a retained schema-only field) and the `loss-positions-total` `theoretical_*` metrics, which belong to a separate feature.
- **F&O-scoped actual-Day-P&L fallback for a row with no resolved model baseline (operator decision, 2026-12-03).** P:2 previously SKIPPED any row with a null `model_day_pnl` (e.g. an F&O leg opened or closed earlier today, where no `prev_settlement_pnl`/baseline exists yet), making it a silent partial sum with no on-screen indicator that did not reconcile with P:1 (which includes every row). Fix, implemented entirely at the frontend aggregation layer — `frontend/src/lib/data/nav.js`'s new `modelDayPnlContribution(r)`, called by both `sumModelDayPnl()` and (per-row, per-account) `NavBreakdown.svelte`'s `_pByAcct`: returns the row's own `model_day_pnl` when it resolved to a real finite number; otherwise, for an F&O leg only (`isFOSymbol`), falls back to that SAME leg's own actual market Day P&L via `baseDayPnlForPosition(r)` — the IDENTICAL SSOT value P:1 (`positionsDayPnlStore`/`portfolioStore.svelte.js`'s `_posTier2`) already sums for this exact row, never a re-derivation. A non-F&O (equity) row gets NO fallback (this pill's own tooltip says "F&O only ... Blind to equity P&L") and still contributes nothing — `sumModelDayPnl()` still returns `null`, never `0`, for a pure-equity or empty book. `PositionRow.model_day_pnl` itself (the backend field) is untouched — the substitution happens only at the aggregation layer, so any other direct reader of the per-row field still sees the honest `null`.
  - Invariant: a row with no resolved model baseline contributes its own actual Day P&L to P:2 (if it is an F&O leg) rather than being silently excluded; an equity row never gets this fallback; and NavBreakdown's per-account/TOTAL "Day Model P&L" figures are computed by the identical helper the pill itself uses, so the popup can never silently diverge from the pill.
  Tests: `frontend/src/lib/__tests__/data/nav.test.js` (`sumModelDayPnl`/`modelDayPnlContribution` fallback cases), `frontend/e2e/navbreakdown_daypnl_ssot.spec.js`.

**NavCard/PerformancePage accurate timestamp — stale intraday-equity deque fixed (2026-12-02)** — Operator: "I want the accurate timestamp when performance page and nav card timestamp when refresh."
- **NavCard's `as_of`.** `_compute_firm_nav()` ([auth.py](backend/api/routes/auth.py)) trusted the module-level `_intraday_equity` deque ([background.py](backend/api/background.py)) as "fresh" whenever non-empty. The deque is only cleared LAZILY — on the next append after an IST calendar-date rollover (`_perf_append_intraday_equity`) — and no append happens at all while every segment stays closed. So after market close, and all weekend, it kept serving a PRIOR session's last tick (both P&L numbers and `as_of`) instead of falling through to `_auth_nav_closed_hours_fallback()`, whose `as_of` is the real, current `daily_book` snapshot capture time. Fix: also require `_intraday_equity_date` (the deque's own marker date) to equal `timestamp_indian().date()` before trusting it; otherwise treated exactly as if the deque were empty.
- **PerformancePage's `.perf-ts-row`.** Always showed `refreshed_at` (live-fetch time, advances to "now" every poll regardless of whether the data is live or frozen). Now prefers the response's own `as_of` (`PositionsResponse`/`HoldingsResponse`, non-null only for an off-hours snapshot) when present, formatted via the same `formatDualTz()` NavCard's own "as of" line uses, labelled "As of" vs "Refreshed" so the row is never misread as a live clock during closed hours. Unaffected during market hours (`as_of` null, same `refreshed_at` value as before).
- Invariant: a timestamp shown next to frozen snapshot data must reflect when that data was actually captured, never a live-fetch moment that happens to be ticking forward against unchanging numbers.
  Tests: `test_auth_nav_off_hours_baseline_diff.py::TestStaleIntradayEquityFallsThroughToClosedHoursSnapshot`, `performance_historical_pnl.spec.js` ("timestamp row prefers the real snapshot as_of over the fetch time").
Invariant: an understated write can only fill a genuine gap, never regress an existing good/interim snapshot. Full history: CLAUDE_HISTORY.md.

**Option premium cash flow is NAV-neutral; only M2M gain/loss moves NAV (operator principle, 2026-12-01; AMENDED 2026-12-03 — see the Kite real-cash NAV fix below)** — Selling an option credits available cash with the premium received; buying one debits it. Neither should move NAV by itself: the cash is only swapped for an offsetting position liability of equal value at that instant, not new wealth created or destroyed. What *does* move NAV is the position's own mark-to-market gain/loss afterward — a real price change, never the premium transfer at entry.
- `_funds_from_df()` ([nav.py:179](backend/api/algo/nav.py#L179)) implements this via `cash = avail_opening_balance + util_option_premium`. `util option_premium` is confirmed live to go NEGATIVE on a net-short book (subtracting the received premium back out) and, by the same logic, positive on a net-long book (adding the paid premium back in) — so it cancels the premium cash flow before `cash` reaches either NAV formula. Only `unrealised`/`pos_m2m` (the open-position M2M leg) is left to actually move NAV from there.
- This generalizes the pre-existing "Only M2M unrealized gains/losses move NAV" framework note in `nav.py`'s own module docstring (the "Operator framework carried over from v3/v4" section) — that note covered holdings vs. collateral; this entry covers the option-premium cash-flow case specifically.
- Invariant: a premium cash flow (received or paid) at entry never changes NAV by itself. NAV changes only with a position's real M2M move or a holding's real price move — never with the mere act of a premium changing hands.
- **AMENDMENT (2026-12-03):** the mechanism above (`cash = opening_balance + option_premium`, used for the Dhan/Groww v4 formula and kept as the INFORMATIONAL `cash`/`cash_total` field for every account) is NOT the mechanism the Kite `nav` formula itself uses anymore. For Kite, this `+option_premium` cash figure is demonstrably NOT day-boundary-stable (confirmed via real `nav_daily` history: a 2026-11-20→21 move of `cash_total` 10.40L→30.97L with holdings/positions unchanged — a +20.6L `nav` jump, ≈2× that day's premium credit, with zero underlying economic change). The Kite formula instead uses `opening_balance − option_premium` (SIGN-FLIPPED) paired with each option row's own `quantity × last_price` market value — see the dated entry immediately below for the full mechanism and why the sign flip, not the addition, is what is actually NAV-neutral at the entry instant.

Full incident history: CLAUDE_HISTORY.md.

**Kite real-cash NAV fix — v5 substituted real cash with stale `cumulative_realized_pnl`, and silently dropped same-day-closed Kite positions (2026-12-03; refined 2026-12-04)** — Two confirmed, live, real-money defects in the 2026-11-30 "v5" per-account NAV formula, found via a live prod investigation (ZG0790, ZJ6294 — the firm's two Kite accounts, ~97% of NAV at the time).
- **Defect A.** `_nav_account_row()`'s `covered=True` branch computed `nav = holdings_mtm + unrealised[qty≠0] + cumulative_realized_pnl + cash_flows_net` — substituting the Console-synced `cumulative_realized_pnl` total for real cash. Not the same number: cash also reflects deposited capital, holdings cost, and premium still owed on open shorts. Live-verified exact gap on ZG0790: v5 understated NAV by ₹6,49,212; on ZJ6294 by ₹2,91,707 — both confirmed to the rupee from the real raw margins + positions rows (not a narrative estimate).
- **Defect B.** Kite always reports `realised = 0` on every row (confirmed live). A position closed same-day keeps its P&L entirely in `unrealised`, but v5 only counted `unrealised` for OPEN (`quantity != 0`) rows, so that closed row contributed NOTHING. Live example: ZJ6294's `GOLD26DEC125000PE`, qty 0, `unrealised=+3,23,900`, `realised=0` — invisible to NAV until the (often-stale) Console sync backfilled it.
- **Fix.** `_resolve_broker_kind_for_account()` ([nav.py](backend/api/algo/nav.py)) now selects the formula by broker IDENTITY, never by `broker_pnl_history` coverage (coverage staleness was itself part of Defect A — relying on it as the formula key would let a future Dhan/Groww Console sync silently inherit Kite-specific field semantics). For Kite: `nav = holdings_mtm + kite_positions_mtm + kite_cash`.
  - `kite_cash` (`_funds_kite_cash_from_df()`) = `opening_balance − option_premium` — confirmed live: `util option_premium` equals MINUS today's net option premium cash flow exactly (a SELL — short open / long close — credits it negative; a BUY — long open / short close — credits it positive, confirmed on ZJ6294's own same-day buyback), so subtracting it restores the real premium flow into SOD cash. **UNVERIFIED, inferred only:** `util option_premium` reflecting ONLY the day's own flow (resetting to 0 the day after a trade when no new trade happens) and `opening_balance` catching up by the settled amount is a MODEL, not an independently confirmed broker behaviour — it is consistent with the real 2026-11-20→21 `nav_daily` swing (see below) and `TestDayBoundaryContinuity` proves the model is internally self-consistent, but neither is direct proof of what Kite actually does day-to-day. Verify with a real Dec-3→Dec-4 `opening_balance` comparison (see the futures-term diagnostic below, which settles both questions at once).
  - `kite_positions_mtm` (`_positions_kite_mtm_from_df()`), classified via the existing `parse_tradingsymbol()` (never a second regex): an option row (ANY quantity, including a same-day-closed `quantity == 0` row) contributes `quantity × last_price` — the open market value, which correctly resolves to 0 for a closed row since its exit premium is already in `kite_cash`. Everything else (futures, or anything unclassifiable) contributes `_kite_nonoption_term()` — see the futures bullet below.
  - `cumulative_realized_pnl`/`cash_flows_net` are now purely informational for every account, never load-bearing for `nav`.
  - Dhan/Groww (`broker_kind != "kite"`) keep the exact pre-fix v4 formula, byte-identical — confirmed via a dedicated regression test.
  - **Decomposition exposed (2026-12-04).** `by_account[acct]` carries two new additive fields, `nav_cash`/`nav_positions` — the EXACT two terms that row's own `nav` was built from (for a Kite row these ARE `kite_cash`/`kite_positions_mtm`; for a non-Kite row they ARE `cash`/`positions_mtm_v4`). `nav == nav_cash + nav_positions + holdings_mtm` is a UNIVERSAL identity across both branches — unlike the pre-existing informational `cash`/`pos_m2m`/`cumulative_realized_pnl` fields, which no longer sum to `nav` for a Kite row. `NavByAccountRow` ([routes/nav.py](backend/api/routes/nav.py)) carries both as additive fields, so a breakdown popup can reconcile.
- **Futures term — working assumption now IMPLEMENTED, not merely flagged (2026-12-04 refinement).** `_kite_nonoption_term()` assumes NSE/MCX's daily futures-MTM cash settlement DOES separately move `opening_balance` for a carried position's prior-day move. Under this assumption: `overnight_quantity == 0` (opened this session) → `pnl` (since-entry, no carry risk); `overnight_quantity != 0` (carried) → TODAY-ONLY M2M — the row's raw `m2m` field on the live-fetch path (the original Kite column, confirmed to survive `_enrich_positions()`'s write-back untouched), or `day_change_val` on the closed-hours snapshot path (added to `_fetch_positions_from_snapshot()`'s synthetic frame alongside `overnight_quantity`), falling through to `pnl` only when neither is available. **Still UNVERIFIED** — not resolved by 2026-12-03's live data (both Kite accounts' only two futures rows had `overnight_quantity == 0`, where `pnl == m2m == day_change_val` exactly, so this fix's reported before/after is unaffected regardless of which branch fires). **Diagnostic for the operator to run** (settles the futures-settlement question AND the "util resets to 0 / opening_balance catches up" model above, in one check — corrected 2026-12-04, second pass: an `opening_balance`-only comparison cannot settle this, since `kite_cash = opening_balance − util`, not `opening_balance` alone):
  - Compute Δ = `(opening_balance − util option_premium)` on Dec 4, read BEFORE any trade that day, minus the same quantity at Dec 3 EOD (use the 2026-12-03 probe's own raw values for the Dec-3 side if no later Dec-3 trade happened). Net out that day's brokerage/charges using the contract note.
  - Read the result per account:

    | Δ (ZG0790 / ZJ6294) | Meaning | Action |
    |---|---|---|
    | ≈ −4,920 / −3,780 | Both the util-reset/catch-up model AND daily futures-MTM settlement hold | None — current code is correct |
    | ≈ 0 | The cash model holds; futures MTM does NOT settle into SOD | Revert `_kite_nonoption_term()` to always use `pnl` (the pre-2026-12-04 shape) |
    | ≈ ±7,86,950 / ±6,71,050 | The util-reset/catch-up model itself is wrong | `kite_cash` needs a different design — the raw readings show the direction |

  This check uses funds fields only, so same-day price moves and the closed-hours-snapshot data mix cannot contaminate it. Keep a SEPARATE sampling of `/api/auth/firm-nav` and raw margins at ~23:59, ~03:00, ~08:05 and ~09:05 IST to check for the unrelated SOD-rollover/positions-snapshot boundary risk flagged below — a step change with no real trade at any of those moments is that bug, not this one.
- **Before/after, computed on the raw margins + positions rows captured by a live prod probe on 2026-12-03 — before this fix was written, and not yet independently re-observed post-deploy (the sandbox this fix was implemented in has no prod/DB access; these figures were recovered from the parent investigation session's transcript, not re-fetched):** ZG0790 ₹1,11,19,348.68 → ₹1,17,68,560.85; ZJ6294 ₹87,01,762.51 → ₹89,93,469.50 (unaffected by the 2026-12-04 futures refinement — see above).
- **Consumer propagation confirmed (2026-12-04).** Every live NAV consumer reads `compute_firm_nav()["nav"]` directly, with no parallel re-derivation: `auth.py`'s `_compute_firm_nav()` (`firm_nav = float(snap.get("nav") or 0.0)`, feeds the public `/api/auth/firm-nav` route and NavCard); `investor.py`'s `_live_firm_nav_with_fallback()` (LP portal unit pricing); `background.py`'s `write_nav_snapshot()`/`_task_nav_compute` (the persisted `nav_daily` row). None of these re-derive NAV independently — the fix propagates to all three by construction.
- **Closed-hours funds path investigated (2026-12-04).** `nav.py`'s `_fetch_funds_from_cache()` reads `_peek("funds")` — an in-process 30s-TTL cache of a fully-built live `FundsResponse` (same object the Funds route itself serves), NOT a `daily_book`-reconstructed value — so it is NOT subject to the `__seg__` segment-collapse issue the "Funds LKG preload" entry above describes (that issue is specific to `_preload_db_lkg_cache()`'s DB-row-based margins LKG, used only when an account is missing from BOTH live and cache attempts). If the cache has expired by the ~23:59 write, `_fetch_funds_phase()` falls through to a live broker call, same as when open. **Margins-segment question, downgraded (2026-12-04 second pass):** `_fetch_margins_local()` ([broker_apis.py](backend/brokers/broker_apis.py)) calls `broker.margins(segment="equity")` only — it never fetches `segment="commodity"`. The live probe data itself largely settles the concern this raised: ZG0790's `util option_premium` of −7,86,950 equals the SUM of rows 2+3's `sell_value` (4,04,850 + 3,82,100 = 7,86,950) EXACTLY, and both rows are MCX GOLD options — so the "equity" segment margins response already includes MCX premium for this account, and an untracked separate NFO position is ruled out as the explanation. Consistent with a unified funds view across segments; NOT independently confirmed against Zerodha's own API docs — flag for the broker-layer owner to confirm, not a blocking open question for this fix.
- **Frontend consumers of the now-broken cash+positions+holdings breakdown, required follow-up (2026-12-04, read-only grep — NOT fixed, frontend is out of this agent's domain).** Two surfaces display Cash / Pos M2M / Holdings Value as a visual breakdown of `nav`, and for a Kite row that breakdown no longer sums (ZG0790 is off by ≈₹19.3L): `frontend/src/lib/PerformancePage.svelte`'s NAV grid (own in-file comment at line ~1019 already describes the STALE 2026-11-30 formula: `"v5": NAV = Pos M2M + Holdings Value + Realized P&L"` — now wrong, the real formula is `nav_cash + nav_positions + holdings_mtm`) and `frontend/src/lib/data/pulseColumns.js`'s `mkNavBreakdownCols()` (its only consumer is that same grid). Needs a frontend-agent follow-up: switch both to the new `nav_cash`/`nav_positions` fields (already exposed on `NavByAccountRow`, see above) and update both stale comments.
  - `write_nav_snapshot()` ([nav.py](backend/api/algo/nav.py)) has the identical problem in the PERSISTED `nav_daily` table: it writes `cash_total=snap["cash_total"]`/`positions_mtm=snap["positions_mtm"]` (the firm-wide informational aggregates) and logs `"cash ₹... + pos ₹... + hold ₹..."` — neither reconciles to `nav` for a Kite-heavy firm anymore. Changing the persisted columns needs a migration — explicitly an OPERATOR DECISION, not implemented here.
- **Boundary risk: cash and positions are now coupled on timing, not independent informational legs (2026-12-04, flagged, not fixed).** If `opening_balance` rolls over before the closed-hours funds cache/positions snapshot pairing is consistent (e.g. Kite resets SOD before 09:00 while `_any_segment_open()`'s fail-closed branch pairs fresh `util`/`opening_balance` with a stale positions snapshot), the new formula can misprice by roughly one day's premium — a magnitude it could not reach before, since the old formula's cash and positions legs were independent informational aggregates. Suggested verification: sample `/api/auth/firm-nav` and raw margins at ~23:59, ~03:00, ~08:05 and ~09:05 IST; any step change with no real trade is this boundary bug.
- **`nav_daily` history, 2026-11-30 through this fix's deploy date, carries the understated value (2026-12-04, flagged, operator decision).** The deploy-day step (~+₹9-10L, ~4.5%) in `nav_daily` is this formula fix, not real performance. If any investor subscription/redemption (`investor_events`) was priced during that window, its units were mispriced off the understated NAV. Operator decision needed: annotate affected rows via `POST /api/nav/{date}/note`, or restate them.
- **Stale operator memory file, flagged for the coordinator (2026-12-04).** The user's memory file `feedback_nav_option_premium_neutral.md` states the `+util_option_premium` cash design is "confirmed... not a gap" — true only for the Dhan/Groww v4 formula and the informational aggregate; a Kite account's own `nav` no longer uses that convention. A future session reading that memory file verbatim would be misled. Needs the coordinator/operator to update it, not something this agent can edit.
- **Flagged, not blocking (2026-12-04).**
  - `_resolve_broker_kind_for_account()` defaults to `"kite"` on any resolution failure, matching `_broker_id_for()`'s own step-3 default — indistinguishable from a REAL Kite id. A cold/unpopulated account registry (the live investigation's own standalone probe hit exactly this) could silently route a Dhan/Groww account onto the Kite formula. Cheaper fix identified, not yet implemented: read `broker_id` directly from the `broker_accounts` DB query `_resolve_conn_keys()` already runs, falling back to the registry only when absent.
  - `kite_cash` (`opening_balance − option_premium`) does not capture every intraday cash flow: a same-day holdings sale, a same-day equity buy, or `avail intraday_payin` are all currently invisible to the Kite formula (same gap the old formula had). Documented as a known limitation in [docs/specs/NAVSTRIP_SPEC.md](docs/specs/NAVSTRIP_SPEC.md) §2, not fixed here.
- Tests: `backend/tests/test_nav_kite_real_cash_fix_2026_12_03.py` (28 tests, incl. the live-shaped ZG0790/ZJ6294 fixture reproducing both the old understated and new corrected totals to the rupee with a `nav == nav_cash + nav_positions + holdings_mtm` reconciliation check, symmetric long/short premium cases routed through the real `_funds_kite_cash_from_df()` sign, a day-boundary test showing the new formula is invariant and the old one swings by exactly 2× the day's premium UNDER THE MODELLED util-reset/catch-up assumption above — not independently verified against real Kite behaviour — and the overnight-carried-future m2m branch); `backend/tests/test_nav_by_account.py` and `backend/tests/test_nav_degraded_fetch_freeze.py` updated for the broker-identity-keyed branch (values recomputed, not weakened).
- Invariant: a Kite account's `nav` never substitutes a Console-synced historical figure for real
  cash, and a same-day-closed Kite row (option or future) is never silently dropped. A non-Kite
  account's `nav` stays byte-identical to the pre-2026-12-03 formula. `nav_cash + nav_positions +
  holdings_mtm` always equals `nav`, for every account, regardless of which formula produced it. See
  [docs/specs/NAVSTRIP_SPEC.md](docs/specs/NAVSTRIP_SPEC.md) §2 for the full formula reference.

Full incident history: CLAUDE_HISTORY.md.

**Dismissible overlay layout and keyboard handling (2026-10-17, commits b1d5979d + 92d29cbe).** `PositionStrip.svelte`'s NavBreakdown popup keeps its header outside the scrolling body (`.ps-bd-body`) and registers Escape through the shared `layerStack.js` coordinator. Invariant: (a) any dismissible overlay must keep its header/close-button OUTSIDE any element with `overflow-y: auto` (scrollbar gutter shrinks shared flex siblings), and (b) any dismissible overlay must register Escape via the shared `layerStack.js` coordinator via `pushLayer()/popLayer()`, never a raw per-element `onkeydown` on a non-focusable element. Full history: CLAUDE_HISTORY.md.

**`fo_entry_baselines` — real underlying price captured at F&O fill time; model_price for same-day legs + real payoff-clip order overlay (2026-12-03)** — A new standalone table (`backend.api.models.FoEntryBaseline`) records the underlying's real market price at the moment of EVERY qualifying option-OR-future fill — opens, adds, reduces and closes alike, any exchange — solving two gaps that share one missing input.
- **Capture — one choke point, no open/close filter at write time.** `orders_postback.py:_pb_write_ledger_fills(..., source=...)` (4 call sites: `_pb_event_kite`, `_sync_algo_order_rows`, `chase.py` terminal-fill, `orders_helpers.py` broker-truth reconcile) builds a plain-primitive spec per filled row and calls `entry_baseline.schedule_entry_baseline_capture()` — a plain SYNC function (mirrors `_pb_schedule_followup_verify`) that fire-and-forgets one `asyncio.create_task(_capture_one(spec))` per spec, tracked in a module-level strong-ref set so a task can't be GC'd mid-await. **Deliberately no `intent == "close"` skip** — the plan's original design (capture only opens, selected by side at read time) was broadened mid-build on explicit operator correction: every fill on an underlying's F&O book is captured, because the payoff-clip consumer needs the real order that caused EVERY transition, not just an opening one.
- **`_capture_one(spec)`** (`backend/api/algo/entry_baseline.py`) skips entirely on `mode != "live"` (sim/paper prices are fabricated), `fill_price <= 0`, `quantity <= 0`, or a symbol that parses as neither `opt` nor `fut`. Otherwise it ALWAYS inserts a row (`INSERT ... ON CONFLICT (algo_order_id) DO NOTHING` — `algo_order_id` is the idempotency key) with order-shape fields (`account`/`symbol`/`exchange`/`side`/`quantity`/`fill_price`) always populated; `underlying_exchange`/`underlying_symbol`/`underlying_price` are NULLABLE and resolved separately:
  - **Future → its own `fill_price` IS the underlying reference, no second fetch, any exchange.** This mirrors this codebase's own established convention (`positions.py:_model_price_futures_leg`'s "a future's basis to spot is assumed constant", applied there to every exchange already) — confirmed, not assumed, before implementing. No staleness gate applies (nothing is fetched late).
  - **Option → anchor via `option_underlying_quote_key()` + one batched `get_market_data_broker().quote()` call**, gated by a 180s staleness guard on `filled_at` (a late capture — e.g. from the 5s postback-followup or chase-reconcile paths — must never be calibrated against a spot fetched long after the real fill). On ANY failure (stale, no anchor, quote error) the row is STILL inserted with the spot fields left `None` — the order-shape fields are useful to the payoff-clip consumer even with no resolved spot.
- **Read-side, one shared function, two different selection rules on top of it.** `entry_baseline.fetch_entry_baseline_rows(session, keys: set[(account, symbol, session_date)])` — deliberately NOT keyed by exchange (a flat→nonzero leg's in-memory state dict in `payoff_clip.py` seeds `exchange=""` for a brand-new leg, so an exchange-inclusive key would silently miss exactly that case; `daily_book`'s own unique constraint is `(date, account, kind, symbol)` — no exchange either, same precedent) — returns ALL matching rows per key, sorted most-recent-`filled_at`-first.
  1. **Consumer 1 — `positions.py:_enrich_model_day_pnl`'s new entry-baseline tier**, for an option leg that fails `_model_leg_has_resolved_baseline()` (no `daily_book` settlement baseline — opened/added-to THIS session). `_model_resolve_entry_map()` scopes the lookup to `session_date_of(ref)` (the row-anchored trading session, matching `anchor_ts`'s closed-hours convention — never wall-clock `date.today()`), `_model_flatten_entry_rows()` collapses to one row PER SIDE (most recent), and `_model_resolve_leg_baseline_inputs()` picks the entry-baseline tier only when the daily_book tier didn't resolve, keyed at read time on `(account, tradingsymbol, side)` where `side` is the row's CURRENT qty sign. **This one rule** — unchanged from the original narrower plan, confirmed still correct once capture broadened to every fill — excludes a same-day reducing/closing fill (its side is opposite the resulting position's sign), gives a fresh baseline on same-day scale-out-then-reopen (newer `filled_at` wins), and self-corrects a reversal, with zero extra bookkeeping. Fixed in the same change: `_enrich_model_day_pnl`'s blanket `if not S_base_map: return` (which skipped the WHOLE per-leg loop, this new tier included, whenever every leg opened today) is now `if not S_base_map and not entry_map: return`.
  2. **Consumer 2 — `payoff_clip.py`'s order overlay + chart spot marker, for EVERY transition frame, not only "today"'s.** `_enrich_frames_with_order_overlay(session, frames)` runs as ONE extra batched post-processing pass inside `reconstruct_position_timeline()`'s already-open session, AFTER both `_build_history_frames()` (left completely pure/I-O-free, unchanged) and the "today" block — it unions every frame's own `changed_legs`' `(account, symbol)` keys against that frame's own `as_of` day into one query. Because the key is EXACT (`account, symbol, session_date` — the frame's own real day), every returned row genuinely IS one of that frame's real fills; **no heuristic is needed to decide "which fill caused this frame"** — this generalizes cleanly to both the live "today" frame and any ordinary historical trading day going forward from whenever this feature shipped (a day from before has nothing captured, by construction — the table starts empty). `TimelineFrame` gained `order_overlay: list[dict]` and `entry_spot: Optional[float]`, both `[]`/`None` when no capture matched (every frame from before this feature existed, or a capture miss).
  - **Overlay shows the ORDER, not the resulting position** — an explicit operator correction mid-build. `_build_transition_rows(changed_legs, order_overlay)` prefers `order_overlay` when non-empty — `_build_order_overlay_rows()` renders `{symbol, qty (the TRADE size signed by side, never resultant position qty), avg_cost (the FILL price, never a resultant average), side, account, kind:"order"}` — and falls back to the EXACT pre-existing position-shaped rows (byte-identical, no `kind` key at all) when empty. `_format_transition_row()`/`_draw_transition_overlay()` branch on `row.get("kind") == "order"` to render "SIDE qty @ ₹price" vs. the prior "qty ±N avg ₹X SIDE account" line and a "Order this frame:" vs. "Position change this frame:" header.
  - `render_frame_curve(legs, changed_legs=None, entry_spot=None, order_overlay=None)` overrides `_resolve_curve_spot()`'s result with `(entry_spot, True)` ONLY when that resolution was NOT already real — a real futures LTP always wins, confirmed by a dedicated test. `entry_spot`/`order_overlay` thread through the one call site in `derivatives.py`.
- **Masking.** `fo_entry_baselines.account` is raw (like `AlgoOrder.account` elsewhere); `_build_order_overlay_rows()` masks via `mask_account()` before anything reaches `_build_frame_figure()`, same guarantee this module's other masked-account callers already give. Consumer 1 reads the raw account directly off `PositionRow` before any masking pass (`_enrich_model_day_pnl` runs before the route-level mask/scope step — confirmed by reading `_fetch()`'s own call order, not assumed).
- **Explicitly deferred, not part of this change:** reusing `daily_book`/`ohlcv_daily` to give a PRE-feature historical frame (one from before this table existed) a real spot too — `ohlcv_daily` is populated only opportunistically, so that fix would make the spot marker flicker in and out across a clip's frames, a separate tradeoff not bundled here. Also deferred: no retention policy was set for this new, now-higher-volume (every fill, not just opens) table — an operator decision for a later pass.
- **Known residual, not fixed:** an orphan-matched postback (`_create_postback_orphan_row`) returns before `_pb_write_ledger_fills` runs, and paper-mode/non-live fills never reach it either — these legs simply keep today's existing degraded behavior (null `model_price` / placeholder spot), same "missed capture = today's behavior" principle applied everywhere else in this feature.
- Tests: `backend/tests/test_entry_baseline.py` (capture skip branches, futures-own-price convention for both MCX and NFO, staleness guard nulls spot but keeps the order-shape row, idempotency, read-side key scoping incl. the exchange-less-key regression), `backend/tests/test_orders_postback.py::TestPbWriteLedgerFillsSchedulesEntryBaselineCapture`, `backend/tests/test_positions_model_day_pnl_per_row.py` (`TestModelResolveLegBaselineInputs`, `TestModelFlattenEntryRows`, `TestEnrichEndToEndEntryBaselineTier` incl. the `S_base_map`-empty-but-`entry_map`-present regression and the stale-yesterday-row exclusion), `backend/tests/test_payoff_clip.py::TestOrderOverlayAndEntrySpotWiring` + `TestEntryBaselineOrderOverlayEndToEnd` (today AND historical frames, futures-LTP-always-wins, byte-identical fallback).
- Invariant: a captured row's order-shape fields (side/quantity/fill price) are available whenever `mode == "live"` and the fill is a real F&O trade, regardless of whether the underlying spot ever resolved. The underlying-spot fields are populated from the future's OWN price with no second fetch, or from a freshness-gated option quote — never fabricated, never a stale late-fetched value presented as "at fill time". A captured row is matched to its consumer by an EXACT key (account+symbol+session_date for the clip; account+symbol+side for the same-session model-price tier) — never a fuzzy/best-effort match for a real-money-adjacent display.

**`entry_baseline_reconcile.py` — day-level backfill for the live-capture gap: historical pre-AlgoOrder trades AND ongoing outside-platform (manual Kite app) trades, one mechanism (2026-12)** — The live capture above only ever sees a fill that passed through this platform's own order-tracking flow. Confirmed, real gap: 37% of historical F&O trades (683 of 1,860, via `broker_pnl_history` tradebook rows vs `algo_orders` row counts for the two Kite accounts) predate the first `AlgoOrder` row ever created (2026-06-18) and never will have one; the operator confirmed trades are ALSO still placed manually via the Kite app directly, ON AN ONGOING BASIS — so this gap never closes on its own. Both are the same gap (a real fill with no `AlgoOrder` row), closed by one mechanism.
- **Unit of work is a POSITION-CHANGE TRANSITION, never a raw tradebook trade/fill row** (2026-12 operator correction to this feature's original per-fill design). A transition (e.g. "opened 50 lots of X") can be composed of several individual trades — partial fills, or several orders placed in quick succession; writing one row per raw trade would put multiple baseline rows in competition for what `payoff_clip.py` considers a single transition frame. `entry_baseline_reconcile.py` instead REUSES `payoff_clip.py`'s own transition-detection machinery WHOLESALE — `reconstruct_position_timeline()` / `TimelineFrame` (the exact day-over-day `daily_book` diff the clip's own rendering path already performs), never a reimplemented parallel diff — and writes exactly ONE `fo_entry_baselines` row per detected transition, using the LAST contributing Kite tradebook trade's own timestamp as the capture moment (reusing `payoff_clip.py`'s already-tested `_tradebook_event_timestamp()`/`_tradebook_event_price()` — the `raw_row['order_execution_time']` parse — rather than a second parser). `quantity`/`side` come from the `daily_book` qty delta (`curr_qty - prev_qty`, in CONTRACTS by construction — never tradebook quantity, which can be in MCX lots), replayed from `reconstruct_position_timeline()`'s own returned `frame.legs` sequence (`_tr_build_qty_history()`). An avg_cost-only change with zero qty delta (e.g. a devolvement cost-basis rebase) is skipped — nothing to anchor a fill price to.
- **Idempotency key is the transition's own identity, never `trade_id`.** `FoEntryBaseline.reconcile_key` (new nullable, UNIQUE column) is `f"{account}|{symbol}|{session_date.isoformat()}"` — the SAME triple the table's own read-side index already keys on — via `ON CONFLICT (reconcile_key) DO NOTHING`. `algo_order_id` is now nullable (its own UNIQUE constraint unchanged; Postgres/SQLite both treat every NULL as distinct, so any number of reconcile-path NULL rows coexist without colliding with each other or a real live-path row). `trade_id` (new nullable, NOT unique) is stored too but is PURELY FORENSIC — a late-posted trade on a re-sync can change which trade was "last" for an ALREADY-captured transition without the transition itself being new, so keying dedup on it would wrongly re-insert.
- **A transition with NO matching tradebook trade is skipped, permanently** — correctly: a settlement/devolvement/expiry-forced qty change has no real trade behind it, so it is not tradebook-reconcilable at all, and this module never revisits a day once its window's resume cursor has passed it.
- **Scope: Kite only.** `_tr_kite_accounts()` filters `broker_accounts.broker_id IN ('zerodha_kite', 'kite')`; non-Kite (Dhan/Groww) accounts are counted and logged once per run (`[ENTRY-BASELINE-RECONCILE] N non-Kite account(s) out of scope ... Dhan's historical_data() is unwired and Groww has no tradebook rows`) — never a silent no-op, matching this codebase's convention of explaining a deliberate gap.
- **Batch pacing and the stall/starvation fix — two rounds of post-review correction.** `DEFAULT_BATCH_SIZE = 80` (account, symbol, transition-day) candidates per daily run. Detection is windowed per F&O root at `_WINDOW_DAYS = 25`: `reconstruct_position_timeline()`'s frame grain is at most ONE frame per CALENDAR DAY (`payoff_clip.py:_build_history_frames()`), so a 25-day window plus the seed frame is 26 frames, comfortably under `payoff_clip.MAX_FRAMES` (30) — chosen specifically so `FrameCapExceeded` can never trip in normal operation (defended anyway: on that exception the resume cursor is left unmoved and retried next run). A per-root resume cursor (`task_markers.entry_baseline_reconcile_cursor_<root>`, same DB-backed pattern as `_edb_marker_date()` in `background.py`) survives a restart; a root with no real history at all is marked caught-up-through-yesterday.
  - **Round 1 fix — advance only past what's genuinely done.** The original design charged budget per leg while only ever advancing the cursor per whole window, so a root whose 25-day window held more changed legs than one run's budget could never complete, and since roots are iterated in one shared budget in sorted order, a stalled root silently starved EVERY root after it, EVERY run — defeating the "ongoing outside-platform trade" half of this feature's own purpose.
  - **Round 2 fix — a FULLY-completed window must advance to its own END, never just its last real transition's own date.** The round-1 fix's first draft had `_tr_process_window()` return the last FRAME's own `as_of` on EVERY exit path, including full completion — so a root that opens, closes, then goes quiet for longer than one 25-day window got its cursor stuck at the close date FOREVER (the next window's own frames would just be an empty/seed-only re-scan of the same stuck date, never advancing), meaning a genuinely new transition (an ongoing manual trade) landing well past that window could never be reached by any later run. Fixed: `_tr_process_window()` returns `(ok, safe_through)` where, on full completion (no budget exhaustion, no broker error anywhere in the window — including the common case of ZERO real transitions), `safe_through = end` (the window's own end); on an early exit, `safe_through` is the last REAL transition frame (never a seed frame, which represents the carried-forward baseline, not a new transition) that completed before the exit. `_tr_process_root()` writes the cursor to `safe_through` either way, never past it.
  - **Frame-boundary budget check.** The budget check sits at each frame's own START, never mid-frame — a frame already in progress always runs to completion (can push `budget[0]` below zero), so a single day with MORE changed legs than the whole per-run budget still finishes in one pass rather than never completing.
  - **Tradebook-sync-lag safety.** Capped at `min(yesterday, synced_through)` — see the dedicated bullet immediately below; the resume cursor can never advance past a day whose own tradebook data the sync script hasn't actually confirmed complete yet.
- **Tradebook-sync-lag cap, and the cross-process cache-staleness fix underneath it.** `_run_pnl_sync_step()` (`background.py`) swallows a launch failure, timeout or non-zero exit and only logs CRITICAL — it never raises — so this job runs regardless of whether the Kite Console sync step it follows actually succeeded (confirmed real incident: killed at its then-900s cap mid-run, 2026-12-03). Without a cap, a `daily_book` transition whose own tradebook rows haven't synced YET reads identically to a genuine settlement-only change (`skipped_no_trade`, permanently, since the cursor then advances past it). Fixed: caps `yesterday` at `min(yesterday, synced_through)`, reading the SAME "month to date synced through" marker (`task_markers.kite_console_pnl_sync_last_mtd_end_date`) the sync script's always-on MTD plan advances only on real success; a missing marker skips the WHOLE run. **The marker read is a DIRECT, single-key `settings` table SELECT, never `settings.get_string()`.** Confirmed by reading `settings.py`: `_CACHE` is populated once at `ramboq_api` boot and refreshed only on a SAME-process `/admin/settings` PATCH — never on a write made by the Kite sync script, which runs as a SEPARATE, short-lived OS subprocess (the exact cross-process trap `kite_console_pnl_sync.py:load_last_synced_through()`'s own docstring already documents, in the opposite direction). Reading via `get_string()` here would silently serve a value frozen at `ramboq_api`'s last boot/cache-reload for the rest of that process's life, falling further behind reality every day the sync script actually advances the marker. A full `settings.reload_cache()` was considered and rejected — it clears and rebuilds the ENTIRE process-global `_CACHE`, introducing a brief empty-cache window for every OTHER concurrent request in the live API process; a single-key SELECT has no such side effect. Verified live on prod (2026-12-03): no `task_markers.kite_console_pnl_sync_last_mtd_end_date` row exists yet at all (the Kite Console sync's first-ever clean run hadn't completed), so this job currently skips entirely on prod — correct, safe behavior for the real current state, not a test artifact.
- **A RAISED broker exception defers; a broker-health PROBE closes the real dead-code gap (fourth review round — the earlier rejection of a probe was itself wrong, corrected here with evidence).** `_tr_resolve_option_underlying()` distinguishes a RAISED exception from `get_or_fetch_intraday()` from a genuinely empty `[]` result; only the latter is treated as a candidate definitive miss. **Verified against the real implementation:** `IntradayStore._broker_fetch()`/`_fetch_raw_intraday()` (`intraday_store.py`) both wrap `broker.historical_data()` in their own `try/except: return []`/`None`, so `get_or_fetch_intraday()` never actually raises for a Kite token-rollover/auth/network/rate-limit failure — a bare exception-based defer alone is dead code for that risk.
  - **The probe, built this round.** `_tr_probe_broker_health(probe_cache, root, exchange)` is tried on an empty-bars result, memoized ONCE PER EXCHANGE per run: resolves the root's own CURRENT front-month future via `symbol_resolver.list_active_futures(root, exchange, limit=1)`, then makes ONE real `get_or_fetch_intraday(..., bypass_cache=True)` call against it for yesterday. An empty/failed probe → `had_broker_error=True` (defer, no insert). A real probe result → the leg's own empty result is a genuine, definitive miss (null-spot insert proceeds). An empty-instruments-cache probe result (`list_active_futures` returns `[]`) is treated as "can't tell" and stays silent (healthy=True) rather than wrongly blaming the broker.
  - **The earlier rejection was WRONG, and corrected after re-reading the real code, not re-asserted.** The original reasoning ("this job runs before the 08:30 IST instrument-cache warm, so a probe could fail spuriously") does not hold: `_get_today_token_map()` (`routes/quote.py:1033`) is LAZILY self-populating on a cold cache — Tier 3 makes a real, synchronous `broker.instruments()` walk when nothing is warm yet; it does not depend on the separate 08:30 pre-warm having already run. An empty probe result at this job's early run time is therefore real evidence of a genuine broker/token problem, not a cache-timing artifact — exactly the opposite of what the earlier draft assumed before this was checked.
  - Kite's own adapter already rate-limits `historical_data()` via `_KITE_RATE_LIMITER` (`backend/brokers/adapters/kite.py`), so no extra throttling was added for the probe's own call.
- **Three genuinely environmental conditions now defer instead of permanently skipping (fourth review round).** `_tr_row_already_exists()` returns `Optional[bool]` — `None` on a query error is a DEFER signal, distinct from both `True` (exists) and `False` (doesn't); `ON CONFLICT (reconcile_key)` already prevents a duplicate insert if the row genuinely does exist, so deferring on an error here is always safe. `_tr_resolve_last_trade()` returns `(resolved_or_None, had_error)` — `had_error=True` for a tradebook-query exception (a DB blip, not a genuine "no trade" answer) AND for the account's own mask-registration being momentarily unavailable (belt-and-suspenders: a live `ramboq_api` log grep (`grep -ohE '[A-Z]{1,2}[0-9]?####' .log/api_error_file*`) confirms registration already agrees with the Kite sync script's own masks for both tracked accounts today — `ZG####`/`ZJ####`/`D1####` observed on both sides — so this is defensive, not a known-live gap).
- **Account-mask mismatch risk — investigated and REFUTED by direct live evidence, not assumed either way.** A real concern was raised: `broker_pnl_history.account` stores `ZG####`/`ZJ####` (prod-confirmed), which LOOKS like `mask_account()`'s own top-docstring's stale example of the "always-ordinal" shape (`Z1####`/`Z2####`). Read `register_accounts()`'s REAL, current algorithm in full (`utils.py`): it preserves the natural first-2-char prefix VERBATIM when there is no collision across the full registered roster, and falls back to broker-letter+ordinal ONLY on a genuine prefix collision (e.g. Dhan's two `DH*` accounts → `D1####`/`D2####`). `ZG0790`/`ZJ6294` never collide on their own 2-char prefixes regardless of what else is registered alongside them, so `ZG####`/`ZJ####` is the CORRECT, expected registered-mask output — not evidence of a scalar-fallback mismatch. Confirmed definitively via a live `ramboq_api` error-log grep showing it currently emits the identical `ZG####`/`ZJ####`/`D1####` masks. `mask_account()`'s own top-of-function docstring example (`'ZG0790' → 'Z1####'`) is itself stale relative to `register_accounts()`'s real, current implementation and should be corrected in a future pass — not done here (out of scope, docstring-only, no behavioural effect).
- **Confirmed coverage limit — `daily_book` itself doesn't go back as far as the tradebook (verified against prod, 2026-12-03, not assumed).** `MIN(daily_book.date WHERE kind='positions')` = 2026-05-08; `MIN(broker_pnl_history.trade_date WHERE report_type='tradebook' AND instrument_type IN ('option','future'))` = 2026-04-01. Since this mechanism detects transitions purely from day-over-day `daily_book` diffing, it structurally CANNOT recover any transition that occurred (and fully closed) before 2026-05-08 — regardless of how rich the tradebook history is. Of the "683 of 1,860" pre-AlgoOrder trades, only the slice falling on or after 2026-05-08 is recoverable by this job; the ~5-week slice before that is a confirmed, permanent gap for this mechanism (a different mechanism, keyed off the tradebook alone with no `daily_book` cross-check, would be needed to close it — not attempted here, out of scope for this change). `_resolve_effective_start_date()` (reused from `payoff_clip.py`, read and confirmed — not assumed — to be a real `MIN(daily_book.date)` query, never a recent-window default) is exactly this boundary.
- **MCX winter-session "D+1" hypothesis — checked against real data, REFUTED.** A concern was raised that a winter MCX settlement snapshot (captured around 00:10-00:15 IST the next calendar day, since the EOD batch runs shortly after the 23:55 winter close) might get dated to the WRONG calendar day in `daily_book.date`, breaking the exact-day tradebook lookup. Checked directly: a real row captured at `2026-11-30 18:41:29 UTC` (= `2026-12-01 00:11 IST`) is stored with `daily_book.date = 2026-11-30` — the TRADING SESSION's own date, not the wall-clock calendar date of capture. Confirmed correct; no fix needed.
- **Open residual, confirmed via real data, NOT fixed — a position closed by a real trade with no trailing `daily_book` zero-row can get attributed to the WRONG day.** Verified against prod: `GOLD26NOV125000PE` (ZG0790) has real `daily_book` rows through 2026-11-22, then NONE for 2026-11-23 through 2026-11-29 (a genuine snapshot gap, not a flat week — the position unambiguously existed on 11-22). This is the SAME documented behavior CLAUDE.md's own "Expiry-day position freeze" entry already describes ("a symbol's `daily_book` rows can simply STOP appearing... once its contract has expired... no trailing qty=0 row") — a PRE-EXISTING characteristic of `daily_book`'s own snapshot writer, not something this job introduces. Because `reconstruct_position_timeline()`'s own `_expire_past_dated_legs()` only force-flattens a leg once the loop reaches a day `>=` that contract's real parsed expiry, a position that was REALLY closed by a trade on, say, 11-23 (several days before its own November expiry) produces NO transition frame until the loop reaches the expiry date itself — and that frame's `as_of` is the EXPIRY date, not the 11-23 trade date. This job's own `_tr_fetch_symbol_trades(..., trade_date=as_of)` then looks for a trade on the EXPIRY date, finds none (the real trade was on 11-23), and correctly, safely bumps `skipped_no_trade` — **never a wrong row, only a missed one**, the same "never guess, skip when uncertain" direction every other skip in this module already takes. Deliberately NOT fixed this round: this limitation is INHERITED from `reconstruct_position_timeline()`/`payoff_clip.py`'s own transition-identity rule (the frame's `as_of` IS the transition's identity for BOTH consumers, by the operator's own explicit "reuse wholesale" instruction) — widening this job's OWN trade lookup to a date RANGE instead of an exact match would make its `(account, symbol, session_date)` attribution diverge from what `payoff_clip.py`'s own frame `as_of` already represents for the SAME transition, reintroducing exactly the two-independent-implementations risk the reuse mandate exists to prevent. Fixing it properly belongs at the `payoff_clip.py`/`reconstruct_position_timeline()` level (so both consumers benefit symmetrically), which is a separate, bigger decision for the operator, not attempted here.
- **Historical underlying-spot resolution — investigated, not assumed, then deliberately NOT given an EOD-close fallback.** A future leg's own traded price IS its underlying reference (same convention as the live path, no fetch). An option leg needs the underlying's HISTORICAL price at the triggering trade's own timestamp, via `intraday_store.get_or_fetch_intraday()`. Investigated what that function does on a cold/too-old request: Tier 3 (`broker.historical_data()`) resolves its instrument token from `_get_today_token_map()` — TODAY's live instrument list — so an anchor future that has itself since expired/rolled (the dominant case for a months-old backfill candidate) has no token there and Tier 3 returns `[]` (a definitive miss, not an exception), with no distinction from "the date is outside Kite's own lookback window" (both converge to the same empty result). Given that, this module does NOT add a coarser `ohlcv_daily`-EOD-close fallback (the kind `positions.py:_model_fetch_unheld_anchor_baseline()` uses for a DIFFERENT, prior-session-close question) — a daily CLOSE price stands in for a specific INTRADAY moment only approximately, and both downstream consumers' own contracts (`positions.py`'s σ-calibration baseline, `payoff_clip.py`'s "the real underlying price at fill time" chart marker) depend on genuine intraday precision; silently substituting a less-precise EOD number would violate that contract rather than honestly degrading it. On a definitive empty/too-old result this module leaves `underlying_exchange`/`underlying_symbol`/`underlying_price` all `None` — the SAME all-or-nothing degrade the live path's `_cb_resolve_option_underlying()` already uses on failure — and still inserts the row with its order-shape fields intact, never retried again once inserted. The resolved spot is the nearest 30-minute bar's own CLOSE to the trigger timestamp, so real precision is roughly ±30 minutes, not exact-to-the-second; and the row's `fill_price` is the LAST contributing trade's own price (never a volume-weighted average across the transition's trades), consistent with using that same trade's timestamp as the capture moment.
- **Runs IN-PROCESS, never a subprocess** — unlike `scripts/kite_console_pnl_sync.py`'s Playwright-driven steps (kept out of `ramboq_api` for the OOM/blocking reasons at `_daily_pnl_sync_cycle`'s own module comment), this only makes plain broker REST calls (`get_or_fetch_intraday()`), the same kind of in-process broker call this backend already makes from dozens of routes/background tasks. Hooked into `_daily_pnl_sync_cycle()` (`background.py`) AFTER the Kite tradebook sync subprocess step (so the `broker_pnl_history` rows it needs already exist) and BEFORE the Dhan steps (so a slow/failing run never blocks Dhan's own sync); same prod-only gate, own try/except so a crash never blocks the Dhan steps either.
- **Live postback-triggered capture path is unchanged** — a live fill is typically the sole trade causing its own transition anyway, `trade_id` stays `NULL` on every live-path row, and this change touches `entry_baseline.py` not at all.
- **Known residual, not fixed:** a day with BOTH a platform-tracked fill and a manual outside-platform fill on the same (account, symbol) shows only the live-path row(s) for that day — the existing-row check is all-or-nothing per `(account, symbol, session_date)`, so the manual fill's own contribution to that day's transition is not separately captured. Narrow in practice (same account+symbol+day collision of a tracked AND an untracked trade).
- Tests: `backend/tests/test_entry_baseline_reconcile.py` (schema: null `algo_order_id` + non-null `trade_id` accepted, `reconcile_key` conflict is a no-op, multiple NULL `reconcile_key`s coexist; per-transition unit: zero-delta/already-existing/no-trade/unregistered-account/session-mismatch skips, futures-own-price with no fetch, option historical-spot resolution via a mocked `get_or_fetch_intraday` incl. a real naive-IST `order_execution_time` format and a late-MCX-evening trade confirmed against a live prod row, the empty-bars degrade-to-null-spot case, the RAISED-exception defer-not-degrade case, BUY/SELL delta-sign resolution; Kite-only scope; cursor read/write round-trip + malformed-value handling + already-caught-up skip; the stall/starvation fix, both rounds (budget-exhaustion mid-window still advances past completed frames; a two-root multi-run scenario confirming neither root starves the other; a FULLY-completed quiet window reaching the window's own end so a root that opens/closes then stays flat for over 25 days still reaches a genuinely new transition ~40 days later); `FrameCapExceeded` handling; the missing-marker-skips-the-run and marker-caps-the-upper-bound cases; the marker-read-bypasses-a-stale-`get_string`-cache case; three environmental-conditions-defer cases (existing-row check raising, tradebook lookup raising, unregistered account); three broker-health-probe cases (probe-confirms-unhealthy defers, probe-confirms-healthy proceeds with the null-spot insert, probe memoized once per exchange); two end-to-end runs confirming a real missing transition is reconciled once and a second run never duplicates it).
- Invariant: this reconciliation job never writes more than one `fo_entry_baselines` row per real position-change transition, keyed by the transition's own `(account, symbol, session_date)` identity — never by a raw trade/fill. A transition with no corroborating tradebook trade is left unreconciled, permanently and correctly, rather than guessed at. A historical spot that cannot be resolved to genuine intraday precision is left `None`, never silently downgraded to a coarser number presented as the real fill-time price. A transient broker failure — confirmed via a live probe, never a bare exception-check alone — is never baked in as a permanent null-spot row. A genuinely environmental condition (a DB query raising, momentary registration unavailability) defers rather than permanently skips. A per-run budget never lets one root's backlog starve every other root forever — the cursor always advances past whatever was genuinely, safely completed, and a fully-quiet window still reaches its own end. This job never looks past a day its own tradebook sync hasn't confirmed complete, read fresh from the DB, never a stale in-process cache.

Full incident history: CLAUDE_HISTORY.md.

---

## Common Tasks — Where to Make Changes

| Task | Files |
|---|---|
| Add new page | SvelteKit route + nav entry in `+layout.svelte` |
| Change page content | `backend/config/frontend_config.yaml` |
| Change Gemini prompt | `backend/config/frontend_config.yaml` |
| Change retry behaviour | `backend/config/backend_config.yaml` |
| Change log verbosity | `backend/config/backend_config.yaml` |
| Add broker account | `backend/config/secrets.yaml` |
| Change deploy routing | `webhook/dispatch.sh` |
| Change tab title / SEO | `frontend/src/app.html` + per-route `<svelte:head>` |
| Change footer | `backend/config/frontend_config.yaml` |
| Change loss threshold | `/agents` page → edit `loss-*` agent condition |
| Change `loss-positions-total` floor / rate gate / cooldown (pure F&O theoretical loss, 3 leaves) | `backend/api/algo/agent_engine.py` (`_LOSS_AGENTS` `loss-positions-total`, `_AE_CONTENT_MATCHED_COND_MIGRATIONS["loss-positions-total"]`, `_update_portfolio_theo_total_history`) + `backend/api/algo/grammar.py` (`_underlying_theo_legs_since_baseline_and_entry`, `_portfolio_theoretical_loss_since_entry`/`_daily`) + `backend/api/algo/grammar_tokens/metric_theoretical_{total,daily}_loss.py` + `metric_theo_total_rate_{abs,pct}.py` |
| Change `loss-positions-underlying-divergence` (signed metric, threshold, cooldown) | `backend/api/algo/agent_engine.py` (the agent dict + `_ae_sync_divergence_cooldown`, `_AE_CONTENT_MATCHED_COND_MIGRATIONS["loss-positions-underlying-divergence"]`) + `backend/api/algo/grammar_tokens/metric_underlying_loss_divergence_signed.py` |
| Grouped rich-alert body (co-firing leaves) | `backend/api/algo/agent_engine.py:_ae_group_alert_rows` + `backend/shared/helpers/alert_utils.py:_tg_rule_line` / `_tg_alert_body` / `_email_alert_body` |
| Change alert recipients | `backend/config/secrets.yaml` on server |
| Change news accumulate / dedup / display window / 2-year retention | `backend/api/routes/news.py` (`_title_fingerprint`, `_is_near_duplicate`, `_DEDUP_WINDOW_DAYS`, `_DISPLAY_WINDOW_DAYS`, `_perform_news_daily_refresh_once`, `_perform_news_retention_purge_once`) + `backend/api/background.py:_daily_content_refresh_cycle` |
| Change Market Outlook generation, prompt or schedule | `backend/shared/helpers/genai_api.py:get_market_outlook` + `backend/config/frontend_config.yaml` (`genai_outlook_system_msg` / `genai_outlook_user_msg`) + `backend/api/background.py` (`_perform_outlook_refresh_once`, `_attempt_outlook_refresh_if_ready`) |
| Deploy notification | `backend/config/backend_config.yaml` on server |
| Market hours | `backend/config/backend_config.yaml` |
| Summary timing | `backend/config/backend_config.yaml` |
| Order-entry grammar | `backend/config/grammars/orders.yaml` |
| Toggle agent default status | `backend/api/algo/agent_engine.py` |
| Expiry pre-close alert + auto-close (exchange-pure, one agent per exchange per role, 4 total) | `backend/api/algo/agent_engine.py` (`expiry-day-{mcx,nse}-preclose-alert`/`expiry-day-{mcx,nse}-itm-auto-close`, `_v2_expiry_preclose_alert_section`, `_v2_expiry_exchange_breakdown_or_empty`) + `backend/api/algo/actions_live.py:_action_live_expiry_auto_close` (unchanged — narrows via `params.exchange`) + `backend/api/algo/grammar_tokens/metric_is_expiry_preclose_{alert,close}_window.py` (`_metric_factory_is_expiry_preclose_window_for_exchange`, `_is_exchange_expiring_exactly_today`) |
| Expiry morning preview (two agents, one per exchange) | `backend/api/algo/agent_engine.py` (`expiry-day-mcx-morning-preview`/`expiry-day-nse-morning-preview`, `_v2_expiry_morning_preview`) + `backend/api/algo/grammar_tokens/metric_is_expiry_morning_preview_window.py` (`_metric_factory_is_expiry_morning_preview_window`) |
| Double-close-prevention guard for expiry closes | `backend/api/algo/expiry.py:_exp_leg_in_flight_this_session` (called from `close_positions()`) |
| Expiry risk alerts (`expiry-nfo-risk-alert` and `expiry-mcx-risk-alert`, split into exchange-pure agents 2026-11-26; the 2026-11-19 merge is historical) — classifier and pre-close window suppression | `backend/api/algo/grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py` (`classify_from_context`) + `backend/api/algo/grammar_tokens/scope_positions_expiring_today_nfo.py` (`qty != 0` filter) + `backend/api/algo/agent_engine.py` (`_EXPIRY_RISK_AGENTS`, `_AE_CONTENT_MATCHED_COND_MIGRATIONS`) + `backend/api/algo/expiry.py` (`classify_prepared`) |
| Expiry close hold/release | `/admin/settings` → `expiry_close_hold_enabled` (inverted: `true`=held, default) |
| Auto-close short option at 90% profit (`exit-tp-short-option-90`) | `backend/api/algo/agent_engine.py` (seed spec + `_v2_exit_tp_short_option_enrichment`) + `backend/api/algo/grammar_tokens/metric_short_option_gain_from_entry_pct.py` + `backend/api/algo/actions_live.py:_al_maybe_stage_agent_close_hold` |
| Generic agent-close hold/release/auto-release infra (`require_release`) | `backend/api/algo/actions.py:_dispatch_live_action` + `backend/api/algo/actions_live.py` (`_al_maybe_stage_agent_close_hold`, `_al_agent_close_recently_cancelled_this_session`) + `backend/api/background.py:_task_agent_close_auto_release` |
| Dhan/Groww margin enforce | `/admin/settings` → `preflight.enforce_margin_{dhan,groww}` |
| Execution mode reset to LIVE on admin/designated prod login | `backend/api/routes/execution.py:reset_to_live_mode` (called from `auth.py:login`) |
| Add MCP tool | `backend/mcp/kite_server.py` @app.tool() |
| Tune MCP audit | `/admin/settings` |
| Update macro data | `backend/config/backend_config.yaml` |
| Day P&L formula | `backend/api/algo/pnl_math.py` (`current_total_profit`, `baseline_diff_day_pnl`) + `frontend/src/lib/data/nav.js` (`baseDayPnlForPosition`, `currentTotalProfit`) |
| Day P&L rollup stores (positions) | `frontend/src/lib/data/portfolioStore.svelte.js` (account/symbol/total rollups); per-row `prev_settlement_pnl` backfilled in route-level responses |
| Lifetime P&L % column (Pulse Positions / derivatives Legs) | `frontend/src/lib/data/pulseColumns.js:_pnlPctValueGetter` (`pnl_pct`) + `frontend/src/lib/data/derivativesMath.js:legPnlPct` — both read the same `|avg × qty|` cost-basis formula, confirmed to agree deliberately |
| Capt % column (lifetime P&L as a % of theoretical Exp P&L) | `frontend/src/lib/data/pulseColumns.js:mkCaptPctCol` (Pulse Positions grid) + `frontend/src/lib/data/derivativesMath.js:legCaptPct` (derivatives Legs grid, wired via `CAND_COLUMN_SPECS`/`CandidateLegRow.svelte`) — null-guarded on near-zero/absent Exp P&L, never Infinity/NaN; Holdings and summary/TOTAL rows deliberately excluded (2026-11 scope decision, not a gap) |
| Baseline query (Day P&L snapshot path) | `backend/api/routes/positions.py:_SESSION_ANCHOR_CUTOFF_TS_SQL` + `_fetch_baseline_pnl_map` (derives 08:00 IST session boundary from `captured_at`, not `date` column; handles holdings-sold CNC split via `kind IN ('positions','holdings')`) |
| Market daily window / WebSocket lifecycle | `backend/api/background.py` + `backend/brokers/kite_ticker.py` |
| Market open/closed check | `backend/shared/helpers/date_time_utils.py:_segment_is_open` (YAML config) or `is_market_open` (gate-shaped dicts) |
| 05:35 IST market-status alert (Telegram always; ntfy only when a segment is open) | `backend/api/background.py:_ds_tick_market_status_report` (trigger) + `backend/api/algo/actions_live.py:_action_live_send_market_status` (handler, registered in `_NOOP_ACTION_HANDLERS` in `backend/api/algo/actions.py`) + `backend/config/grammars/agent_grammar.yaml` (`send_market_status` token) + `market-status-report` built-in in `backend/api/algo/agent_engine.py` |
| MCX evening-closed holiday handling | `backend/brokers/broker_apis.py:_fetch_mcx_evening_closed_dates` + `_upsert_mcx_evening_closed_sessions_coro` |
| Pulse Chg% / Day P&L % denominator | `frontend/src/lib/data/pulseUnified.js` (`_prevCloseSsot`, `finalizeRows`) |
| Derivatives Legs / Paired / Exp Close view (dropdown, default Legs grouping) | `frontend/src/routes/(algo)/admin/derivatives/+page.svelte` (`legsTab`) + `frontend/src/lib/data/candidateRowComposition.js:composeDisplayedCandidates` + `frontend/src/lib/data/pairGroupSort.js:sortRowsByAccountOnly` |
| Postback subscribe new instrument | `backend/api/routes/orders.py:_subscribe_filled_pairs()` — canonical helper resolves (symbol, exchange) to token and calls `subscribe_with_sym()` (NOT bare `subscribe()`, which silently drops ticks). Wired into: Kite/Dhan/Groww postbacks, admin reconcile sweep, open-order watchdog, chase terminal-fill detection |
| `cancel_all_orders` CLI statement | `frontend/src/lib/command/grammars/agents.js` (bare-statement compile kind) + `backend/api/routes/orders.py` (`POST /api/orders/cancel-all`) + `backend/api/algo/actions_live.py` (`cancel_all_orders_scoped` shared helper) |
| F&O order qty convention | `backend/api/routes/orders_place.py:_ticket_validate_input` + `frontend/src/lib/order/orderTicketSubmit.js` |
| NAV breakdown | `frontend/src/lib/data/nav.js` + `backend/api/algo/nav.py:compute_firm_nav` |
| Kite real-cash NAV formula (per-account `nav`, cash sign, options vs. futures M2M) | `backend/api/algo/nav.py` (`_resolve_broker_kind_for_account`, `_funds_kite_cash_from_df`, `_positions_kite_mtm_from_df`, `_kite_nonoption_term`, `_nav_account_row`) |
| LTP-override scaffold | `backend/api/helpers/ltp_patch.py` |
| Mask account in text | `backend/shared/helpers/utils.py:mask_account_in_text` |
| Mask account in log records (all handlers + `log_events`) | `backend/shared/helpers/log_store.py:_AccountMaskFilter` (wired in `ramboq_logger.py:get_logger`) |
| Account mask registry incl. numeric Dhan client_id | `backend/shared/helpers/utils.py:register_accounts(accounts, client_ids=)` |
| Snapshot freshness check config / DSN | `scripts/check_stale_snapshots.py` (`yaml.safe_load`, `_build_dsn` quoting) |
| Ticker idle state on non-trading days | `backend/api/background.py:_ticker_calendar_refresh_idle_status` + `frontend/src/lib/data/brokerHealthState.js:brokerAccountDisplayState` |
| Closed-hours broker-call gating (order-poll sweeps; the trail-stop/OCO tasks the label named were deleted in T3.2, bracket-removal) | `backend/api/background.py:is_any_segment_open_cached` (fails open) + `_resolve_market_status_today` (once-per-IST-day cache); call site `backend/api/algo/order_poll.py:_task_order_poll` |
| Ticker nightly WS stop/restart, conn_service (DB-calendar driven: MCX close+1 min / next open) | `backend/brokers/service/app.py:_task_daily_ticker_cycle` (+ `_restart_ticker_for_new_day`) + `backend/brokers/service/calendar_gate.py:resolve_mcx_gate_bounds` / `ticker_quiet_window_now` (reads `exchange_schedule`) + `backend/brokers/kite_ticker.py:TickerManager.disconnect_keep_reactor` |
| Postback fan-out | `backend/api/routes/orders.py:_postback_broadcast_fanout` |
| Ticket placement | `backend/api/routes/orders_place.py:ticket_order_handler` |
| Basket order | `backend/api/routes/orders_basket.py` |
| Percentage formatters | `frontend/src/lib/format.js` |
| Chart self-heal threshold | `/admin/settings` |
| Backfill admin endpoint | `POST /api/admin/persistence/backfill` |
| Backfill CLI | `scripts/persistence_mode.py` + `scripts/backfill_ohlcv.py` |
| Perf dashboard | `frontend/src/routes/(algo)/admin/metrics/PerfRuntimeTab.svelte` (moved from `admin/perf/+page.svelte`; row corrected 2026-11, found stale during T3.5 doc cleanup, unrelated to Bracket) |
| Virtual root display | `backend/api/algo/symbol_resolver.py` + `frontend/src/lib/data/rootOf.js` |
| Underlying spot resolution | `frontend/src/lib/data/resolveUnderlying.js:resolveUnderlyingTradingsymbol` + `frontend/src/lib/data/underlyingSpotStore.svelte.js:getUnderlyingSpot` (derivatives Snapshot, NavStrip, and Pulse Exp P&L) |
| Real-anchor-contract display consistency (MCX bimonthly roots, held positions) | `frontend/src/lib/data/resolveUnderlying.js:resolveAnchorContractSpot`/`pickHeldAnchorContract`/`resolveDisplayUnderlyingTs` + `backend/api/schemas.py:PositionRow.underlying_anchor_contract` + `backend/api/routes/positions.py:_enrich_position_greeks`/`_subscribe_mcx_anchor_contracts_nowait` + `backend/api/background.py:_add_mcx_spot_anchors` |
| MCX lot-size overrides | `backend/api/routes/instruments.py` |
| Chart state (symbol, range, OHLCV) | `frontend/src/lib/data/chartStore.svelte.js` |
| Activity tab persistence | `frontend/src/lib/data/activityStore.svelte.js` |
| Order ticket prefill | `frontend/src/lib/stores.js` |
| Order reconcile / broker-truth check | `backend/api/routes/orders_helpers.py:get_broker_order_truth` / `apply_order_truth` (the accessor) + `backend/api/algo/order_poll.py` (`reconcile_row_and_followup`, `_task_order_poll`) |
| F&O entry-baseline capture (real underlying price at fill time) | `backend/api/algo/entry_baseline.py` (`schedule_entry_baseline_capture`, `_capture_one`, `fetch_entry_baseline_rows`) + `backend/api/routes/orders_postback.py:_pb_write_ledger_fills` (the one capture choke point, 4 call sites) + `backend/api/models.py:FoEntryBaseline` |
| Same-day model_price entry-baseline tier | `backend/api/routes/positions.py` (`_model_resolve_leg_baseline_inputs`, `_model_resolve_entry_map`, `_model_flatten_entry_rows`) |
| Payoff-clip order overlay / real entry-spot marker | `backend/api/algo/payoff_clip.py` (`_enrich_frames_with_order_overlay`, `_build_order_overlay_rows`, `TimelineFrame.order_overlay`/`.entry_spot`, `render_frame_curve`) |
| Update feature spec | `docs/specs/<NAME>_SPEC.md` |
| Update operator guide | `docs/guides/<NAME>_GUIDE.md` |
| Update architecture doc | `docs/DESIGN_GUIDE.md` → regenerate with `python3 docs/generate_pdf.py` |
| Add audit snapshot | `docs/audits/AUDIT_<TOPIC>.md` |
| Update ops runbook | `docs/deployment.md` |
| Chase Kill / CANCEL_FAILED retry | `backend/api/routes/orders.py:kill_chase` + `chase.py:mark_order_killed` |
| Kite Console P&L / tradebook / ledger backfill (Playwright, cooloff-isolated) | `scripts/kite_console_pnl_sync.py` (`--mode backfill\|sync`, `--segment`, `--ledger-only`) + `KiteConsolePnlSync` in `backend/api/models.py` |
| Dhan historical trade / ledger backfill (REST SDK, shared token) | `scripts/dhan_pnl_sync.py` + `backend/brokers/adapters/dhan.py` (`trade_history`, `ledger_entries_raw`, `funds_ledger`) |
| Historical order / trade / funds / Console P&L routes | `backend/api/routes/history.py` (`/api/admin/history/*`) + the seven `get_*_history` / `get_pnl_summary` MCP tools in `backend/mcp/kite_server.py` |
| P&L reconciliation disagreement alert | `backend/api/algo/event_agents.py:PNL_RECONCILIATION_AGENT` (`pnl-reconciliation-alert`) + `alert_routing.py:_PER_SLUG_OVERRIDES` |
| Auto-staged hedge leg (`hedge_pct`) | `backend/api/algo/hedge_strike.py` + `backend/api/algo/actions_live.py:_action_place_order` (hedge helpers) + `frontend/src/lib/order/OptionChainTab.svelte` (Hedge checkbox) + `docs/specs/AGENTS_GRAMMAR_EBNF.md` (spec) |
| Alert identity line + email subject ("Alert:" label) | `backend/shared/helpers/alert_utils.py:dispatch_payload` (merged `alert_line`) + `_email_alert_body` |
| MCX real per-contract expiry (live freeze filter) | `expiry_freeze.py:_mcx_future_real_expiry` |
| MCX option-to-future devolvement/pricing resolution (the one shared rule) | `backend/api/algo/derivatives.py:resolve_mcx_option_underlying_future` (pure core) + `_mcx_futures_by_root_index` (per-root cache) — consumed by `lookup_future_for_option`/`_resolve_monthly_option_future`, `option_underlying_quote_key`/`_mcx_nearest_future_symbol`, and `backend/api/algo/expiry.py:_mcx_devolvement_future_symbol`/`_future_matches_option_devolvement` |
| MCX DST-aware non-agri close time (23:30 in-DST / 23:55 winter) | `backend/api/algo/derivatives.py:mcx_non_agri_close_time`, used by `options.py` (`/analytics`, `/strategy-analytics`, `/chain-snapshot`) and `backend/api/algo/expiry.py` (`ExpiryEngine._compute_theta`, `_parse_segment_close_times` via `resolve_dst_aware_sessions`). Self-maintaining `exchange_schedule` DB sync wired: `broker_apis.py:_sync_mcx_dst_close_time_coro` in `background.py:_task_holiday_refresh` — confirmed live on dev (`close_time: 23:55:00` queried directly from `exchange_schedule`); prod still on `dev` only, pending the operator's "deploy" (see CLAUDE.md entry's "Live DB state" bullet). Order-placement gate: `date_time_utils.py:resolve_dst_aware_sessions`, used by `_segment_is_open()` and `agent_engine.py:_ae_segment_flags` — confirmed on dev via the real `_ticket_gate_market_hours_and_align_price()` at 23:40/23:56 IST on a genuine future trading day. Ticker connectivity window (idle badge, first-connect restart tick, SessionGuard cold-start catch-up, stop-ticker reason text): `backend/api/background.py:_ticker_window_end`, used by `get_ticker_calendar_status`, `_ds_tick_ticker_restart`, `_sg_recover_ticker_connect`, and `_snapshot_stop_ticker` |
| Cross-midnight snapshot/settlement trigger resolution (exchange_clock.py) | `backend/api/helpers/exchange_clock.py:_effective_gate_rows_for_date` / `_anchor_snapshot_datetime` / `_effective_snapshot_day_offset` |
| Options expiry-curve cache (leg-curve cache, bypassed at eval_T<=0) | `backend/api/routes/options.py:_strategy_compute_curves` |
| generic_notice body (plain text, no origin line — see "Alert message format") | `event_agents.py:_render_deploy_sync` (pass-through) + producer `msg` in `background.py` |
| Alert channel set for a seeded agent | `backend/api/algo/alert_routing.py` (`_PER_SLUG_OVERRIDES`, `_TIER_DEFAULTS`, `resolve_channels`) — not the agent's spec |
| Alert identity header label ("Agent:" vs "Source: ... triggered ...") | `backend/shared/helpers/alert_utils.py:resolve_source` (SSOT) → `format_notification_header` / `dispatch_payload`; a producer sets `source_type="process"` + `source_name` on its log record (see "Alert identity SSOT" above) |
| Alert trailing tag (action / process / alert-agent / level hashtags) | `backend/api/algo/event_agents.py:_resolve_tag_labels` (shared by `_agent_tag_line` and `_agent_pill_html`) |
| Convert a direct-send alert path to log+agent (market status / postback cancel pattern) | Log via `_DISPATCH_LOGGER` with `alert_event`/`agent_id`/`agent_name` in `extra`. Do NOT pass `channels`: routing is `alert_routing.py`'s job, and `notify=` is retired (`0216d534`) → new seeded agent + renderer in `event_agents.py` (see "Alert-agent audit, all 4 waves" above) |
| Deploy-sync Telegram channel (dedicated bot/chat) | `event_agents.py:_send_telegram_deploy_html` + `CHANNELS["telegram_deploy"]` + `alert_routing.py` (`deploy-sync-alert` row); secrets `telegram_bot_token_deploy` / `telegram_chat_id_deploy` |
| Deploy script Telegram ping (no ntfy, no email) | `webhook/notify_deploy.py` |
| Forced email for action-required alerts | `event_agents.py:_apply_action_required_email_gate` (applied in `_dispatch_record_channels`) |
| Alerts tab: merge of `alert`-tagged log rows | `backend/api/routes/alerts.py:_build_log_alert_stmt` / `_log_event_to_alert` / `alert_history` |
| DSL-rendered email table cell wrap / styling (`format_html_table`) | `backend/api/algo/grammar_tokens/format_html_table.py:_html_table` (every `th`/`td` style literal). The alert email body is a separate helper in `alert_utils.py` |
| Derivatives Greeks / Risk card layout and header decoration, Legs dropdown width, St column on Legs view | `frontend/src/routes/(algo)/admin/derivatives/+page.svelte` (`.opt-kv-greeks`, `.opt-kv-greeks .kv-k-greek`, `.opt-kv-risk`, `.opt-kv-risk .kv-risk-colhdr`, `.cand-view-select`, `.cand-grid-no-state`, `legsTab` guards) + `CandidateLegRow.svelte` St cell |
| Plain-text Telegram send (no `parse_mode`) | `backend/shared/helpers/alert_utils.py:_send_telegram` / `_send_telegram_info` |
| Origin line on every alert | `backend/shared/helpers/alert_utils.py:format_notification_header` |
| Trailing action-agent/alert-agent tag (hashtag/pill) on every alert | `backend/api/algo/event_agents.py:_send_channel` (`_agent_tag_line`, `_agent_pill_html`, `_alert_agent_source_slug`, `_tag_token`) |
| Order display "Agent: manual"/"Agent: name" chip | `backend/api/routes/orders.py:_chase_row_to_info` (`agent_origin`, `_fetch_agent_name_map`) + `frontend/src/lib/order/OrderCard.svelte` |
| Visitor-report weekly Telegram cadence | `backend/api/background.py:_visitor_report_send_telegram_today` (called from `_task_visitor_log_daily`) |
| Action scope by trader role/user (cancel_all_orders, chase_close_positions) | `backend/api/algo/actions_live.py:_al_resolve_scope_accounts` / `_al_accounts_for_trader_role` / `_al_accounts_for_trader_user` |
| Agent DSL grammar (compile / decompile) | `frontend/src/lib/command/grammars/agents.js` + `consoleDispatch.js` (`updateConsoleAgent` sticky-false) |
| Saved-agent preamble execution (every-cycle / once / cooldown) | `backend/api/algo/agent_engine.py:_cycle_run_preamble` |
| Tab or reload shows blank instead of last-good data (SWR) | `frontend/src/lib/data/marketDataStores.svelte.js:ordersStore` (`createDataStore`); LogPanel tabs via `persistentCache.js` `cachedRead`/`cachedWrite` ([LogPanel.svelte:370](frontend/src/lib/LogPanel.svelte#L370)); derivatives strategy cache ([+page.svelte:4741](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L4741>)); `underlyingSpotStore.svelte.js:loadUnderlyingSpots` Tier-2. Hydration never sits inside a `$derived`-read function (see "Reactive safety" under Key Patterns) |

---

## Custom slash commands

Workflow shortcuts in `/.claude/commands/`:

- **`/impl`** — Read `.claude/PLAN.md`, dispatch agents, loop tests to green, commit — ready for `/ddev`
- **`/ddev`** — Run tests (pytest + svelte-check); push to dev only if both pass
- **`/dprod`** — Update docs/spec/DESIGN_GUIDE/PDF + CC gate; merge dev→main; push prod
- **`/depl`** — Full pipeline: impl → ddev → dprod in one command (bypass-permissions)
- **`/tlm`** — Run daily TLM audit pipeline, parse P1 findings, fix + commit
- **`/cc`** — Show cyclomatic complexity grades (C/D/E/F summary + top 10 hotspots)
- **`/push`** — Quick push workshop→dev→main (no test gates — doc/config-only changes only)
- **`/tprep`** — Batch-find test/coverage gaps against current CLAUDE.md gates, write+fix to green, commit to `workshop`
- **`/refact`** — Batch-find CC-gate hotspots (D/E/F), refactor to clean with no behavior change, commit to `workshop`
- **`/prep`** — `/tprep` then `/refact` in one pass, merged report (still `workshop`-only, never pushes)
- **`/btprep`** / **`/brefact`** / **`/bprep`** — Unattended nightly wrappers around `/tprep` / `/refact` / `/prep`, logging each run to `docs/audits/NIGHTLY_BATCH_LOG.md`. `/bprep` is the one the 01:00 IST nightly schedule invokes (`scripts/nightly_batch_runner.sh`, gated via a launchd job the operator loads explicitly — see that script's own header for why)
- **`/council`** — Dispatch the 6-perspective planning council (architect/ux/risk/perf/devil/research), auto-invoked in plan mode for non-trivial tasks
