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
(2026-10-24; commits `fbb9b785`, `d67266f2`, `f04437cc`)** — A broad audit found raw broker
account codes reaching logs and notifications despite the `mask_account()` convention. Three parts.
- **Central log filter (`fbb9b785`).** `_AccountMaskFilter`
  ([log_store.py:59](backend/shared/helpers/log_store.py#L59)) is attached to the same
  `QueueHandler` as `OriginFilter`, inside `get_logger()`
  ([ramboq_logger.py:112](backend/shared/helpers/ramboq_logger.py#L112)). It is NOT in the later
  per-handler loop. That loop runs on the `QueueListener` thread, after `prepare()` has already
  baked the message, and it misses `log_store_handler`. Placing the filter at enqueue time means
  console, file, error-file and `log_events` (and so the alert pipeline) all get masked text. The
  filter also masks `exc_text`, because an exception's own text (e.g. `KeyError: 'ZG0790'`) would
  otherwise bypass message-only masking.
- **CRITICAL alerts now match `ERROR_AGENT`.** `tags_for()`
  ([log_store.py:136](backend/shared/helpers/log_store.py#L136)) stamps `"error"` on every CRITICAL
  record. `ERROR_AGENT` requires that literal tag, so a bare `logger.critical(...)` never alerted
  before. The stored agent condition was deliberately left alone. Editing it would need a
  `SEED_VERSION` bump, and the `in` operator does not fit `_eval_log()`'s matching shape. A
  CRITICAL record that carries `alert_event` is skipped by `_error_agent_self_alerted()`
  ([event_agents.py](backend/api/algo/event_agents.py)), so dedicated CRITICAL agents do not
  double-fire.
- **Producer fixes (`d67266f2`).** The market-open/close summary tables in `alert_utils.py`
  (`_build_funds_rows`, `_summary_holdings_rows`, `_summary_positions_rows`,
  `_partial_outage_warning_lines`) used to send raw account codes in every Telegram and email row.
  They now mask before building content. Four MCP ping sites in `routes/lab.py` (cancel-live,
  cancel-paper, modify-paper, modify-live) now mask, not only the place-ping. The
  `template_attach.py` broker-resolution catch and the three `event_agents.py` renderers
  (`_render_partial_gtt`, `_render_template_attach`, `_render_gtt_not_accepted`) scrub free text with
  `mask_account_in_text()`. `connections.py` logs Dhan token-response status and keys only, never the
  body. Exception text in `chase.py` is masked at source. (**REMOVED — Bracket/Template/GTT
  (T3.1–T3.4, 2026-11)**: `template_attach.py` and its broker-resolution catch no longer exist; the
  three named `event_agents.py` renderers were removed with it. The rest of this entry — the central
  log filter, CRITICAL/`ERROR_AGENT` matching, and the numeric Dhan `client_id` fix below — is
  unaffected and still live.)
  - **Double-mask guard.** `mask_account()` is NOT idempotent. Re-masking `Z1####` yields `Z#####`.
    The `actions_live.py` re-raise sites are therefore left unmasked on purpose, because `chase.py`
    already masked the value upstream. Do not add a second mask at those sites.
- **Numeric Dhan `client_id` (`f04437cc`).** Dhan's numeric `client_id` is a different value from
  the internal `DH3747`-style code. It was never in the registry and fell through to the
  digit-stripping fallback, which yields all `#`. `register_accounts()`
  ([utils.py:243](backend/shared/helpers/utils.py#L243)) now takes `client_ids` and ALIASES each
  one to its account's already-computed mask. It does not derive a new mask from the numeric
  digits, because both real Dhan ids share their first two characters and would collide. The
  mapping is threaded through `connections.py`, `brokers/service/schemas.py` and
  `brokers/service/routes.py`. `_pb_redact_payload_for_log()` in `orders.py` masks the value
  instead of dropping the key.
  - **Deploy coupling.** This touches `backend/brokers/`, so it takes effect only after a PROD deploy
    that sets `CONN_TOUCHED` (see the Things to Avoid note on `ramboq_conn`).
- Invariant: a raw broker account identifier, alphanumeric or numeric, never reaches a log file,
  `log_events`, Telegram, ntfy or email unmasked. Tests: `test_log_store.py` (filter and
  `tags_for`), `test_dhan_numeric_account_mask_2026_10_24.py`.

**Singleton Connections** — thread-safe startup init. On `RAMBOQ_USE_CONN_SERVICE=1` populates 
registry with RemoteBroker stubs.

**RemoteBroker.translate_qty** — `RemoteBroker` (active when `RAMBOQ_USE_CONN_SERVICE=1`)
inherits a no-op `translate_qty` from the base class; it MUST override to forward to the
conn service so MCX/NCO contracts→lots translation happens correctly. Fixed 2026-07-15:
`backend/brokers/client/remote_broker.py` delegates via `self._call("translate_qty", ...)`.
Any new broker proxy layer must do the same — failing to do so sends raw contract qty
(e.g. 100 contracts) as 100 lots to the Kite adapter, hitting the 50-lot ceiling.

**Kite REST login hammered `kite.zerodha.com/api/login` for 6+ hours with no cooloff — no
cross-call memory after a login failure (2026-11-20 NSE-open incident; commit `78ee0b1e`)** —
Account ZG0790's REST login returned `400 Bad Request` from `https://kite.zerodha.com/api/login`
continuously from the night of 2026-11-19 into NSE open on 2026-11-20. That is 800+ failures over
6+ hours with zero successes. The operator's manual browser+TOTP login for the same account
succeeded, which rules out bad credentials. The pattern matches a documented Kite-Connect developer-forum
report: Zerodha's bot/anomaly detection flags the calling server IP after repeated automated attempts and
rejects further automated requests from it. A manual login from a different IP still works.
- **Why it never self-healed.** `get_kite_conn()` had no cross-call cooldown. Every broker-data request
  (positions, holdings, margins, quote) re-triggered a fresh `login()` → `totp_authenticate()` →
  `setup_access_token()` sequence. Each of those three, plus `get_kite_conn()` itself, is wrapped in
  `@retry_kite_conn(_retry_count)` (default 3 attempts with exponential backoff). One `get_kite_conn()`
  call could therefore fire up to ~9 real POSTs before giving up. The next request, seconds later,
  repeated this with no memory of the prior failure. The process itself kept the provider-side block alive.
- **The precedent that Kite never got.** `DhanConnection` already has a cross-call login cooloff.
  `_DHAN_LOGIN_COOLOFF_PATH` ([connections.py:69](backend/brokers/connections.py#L69)) is set on failure
  (`_login_blocked_until`, a flat 120 s window) and persisted to disk. The check is
  `_check_login_rate_limit()` inside `DhanConnection` ([connections.py:656](backend/brokers/connections.py#L656)).
  `KiteConnection` ([connections.py:434](backend/brokers/connections.py#L434)) had no equivalent.
- **The fix.** `_KITE_LOGIN_COOLOFF_PATH` ([connections.py:79](backend/brokers/connections.py#L79)) +
  `_login_blocked_until`/`_login_fail_streak` on `KiteConnection.__init__`
  ([connections.py:480-481](backend/brokers/connections.py#L480)) + the restore-on-boot read
  ([connections.py:515-516](backend/brokers/connections.py#L515)) + the cooloff gate inside
  `get_kite_conn()` ([connections.py:616](backend/brokers/connections.py#L616)) + the new
  `_attempt_login_with_cooloff()` ([connections.py:659](backend/brokers/connections.py#L659)), which
  wraps `init_kite_conn()` and is the sole place the cooloff is set or cleared.
  - *Per-account cooloff on login failure.* `_login_blocked_until` is set on each failed login. It is
    persisted to disk, so a process restart does not re-arm immediate hammering.
  - *Escalation across consecutive failures.* 120 s → 240 s → 480 s → 960 s, capped at 1800 s (30 min).
    This deliberately escalates past Dhan's flat window. Zerodha's IP-level anomaly block has no
    documented fixed duration, so a short flat window risks re-triggering it.
  - *Short-circuit while cooling.* While in cooloff, `get_kite_conn()` raises immediately with no outbound
    HTTP call.
  - *A valid cached token is never blocked.* The gate sits after `_validate_or_clear_kite_token()`
    returns `False`, so a still-valid cached access token is unaffected by the cooloff and still returns
    normally — only a genuinely new login attempt is ever blocked.
  - *The real chokepoint.* `_kite_or_none()` (`backend/shared/helpers/decorators.py`, used by
    `@for_all_accounts`) calls `get_kite_conn(test_conn=True)` unconditionally on every broker-data
    fetch for every account — this is why a stuck login retried on every poll cycle. Gating the one
    `get_kite_conn()` chokepoint was sufficient; no other call site exists.
  - Tests: `backend/tests/broker/test_kite_login_cooloff.py` (14 tests) +
    `backend/tests/broker/conftest.py` (new autouse fixture isolating both the Kite and the
    pre-existing Dhan cooloff disk paths to `tmp_path` for every broker test — closes a latent
    test-isolation gap that existed for Dhan's cooloff too).
- **Not fixed by this change — a separate, open issue.** Account ZJ6294, the active ticker account, has its
  KiteTicker WebSocket rejecting every reconnect with `403 Forbidden`, since the scheduled 08:00 IST
  daily ticker-restart boundary. Its REST token was renewing normally. This entry does NOT cover that
  WebSocket failure. It remains an open follow-up and is not described as fixed here.
- Invariant: a connection layer must never retry a non-transient auth failure unconditionally on every
  call. A login failure needs the same cross-call cooldown memory `DhanConnection` already has,
  escalating on repeated failures. The system must not itself become the reason a provider-side
  anomaly or rate-limit block persists.

**Per-account failures degrade one account, never the batch — six broker-resilience fixes (2026-11-20;
uncommitted this session)** — Live incident: ZG0790's Kite login got stuck, and a three-part audit
found the same defect class in five more places. A single account's failure could vanish silently,
abort the whole multi-account batch, or stop ticker failover. Each fix below degrades only the account
it affects.
- **Ticker failover advances past a dead candidate.** `_attempt_failover_swap()`
  ([app.py:434](backend/brokers/service/app.py#L434)) used to try only `eligible[0]` per 30s watchdog
  cycle. A top-priority account with no live token ended the cycle, and that same dead account was
  re-picked every cycle. `_first_live_failover_candidate()`
  ([app.py:202](backend/brokers/service/app.py#L202)) now walks the full list. It skips any account
  for which `_is_login_cooling_off()` ([app.py:176](backend/brokers/service/app.py#L176)) is true, and
  resolves credentials on the rest in order. It logs once per cycle, after the list is exhausted. The
  cooloff read goes through `KiteConnection.is_login_cooling_off()`
  ([connections.py:736](backend/brokers/connections.py#L736)), which wraps the existing
  `_login_blocked_until` field. The stale "insertion-order tie-break" comment now matches the real
  sort key, `(priority, account_code)` ([app.py:144-147](backend/brokers/service/app.py#L144)).
- **The per-account signal survives the conn_service boundary.** Prod and dev both run with
  `RAMBOQ_USE_CONN_SERVICE=1`, so broker calls execute in a separate process. `InternalAccountEnvelope`
  ([schemas.py:76](backend/brokers/service/schemas.py#L76)) gained `account`, `stale`, `stale_since`
  and `fetch_failed`. Before this, an account that failed with no in-memory LKG vanished from the
  response, and the response looked fully healthy. That is the normal state right after every
  conn_service restart. `_df_list_to_per_account()`
  ([routes.py:178](backend/brokers/service/routes.py#L178)) now emits one envelope per
  `_per_account_signal` entry, including zero-row failed accounts. It no longer emits one coarse
  envelope keyed on the first row's account. `_fetch_per_account()`
  ([sync.py:51](backend/brokers/client/sync.py#L51)) rebuilds the same `.attrs` keys that
  `_stale_substitute_frame()` sets in-process ([sync.py:88-105](backend/brokers/client/sync.py#L88)).
  Downstream readers in `positions.py` therefore see one shape in both modes. Two fixes that were inert
  under cutover are now live: the 2026-09-27 `stale_since` no-restamp rule and the margins STALE badge.
  The async sibling `backend/brokers/client/api.py` has the same gap. It was left untouched.
- **conn_service preloads the DB last-known-good tier on boot.** Only the main API process ran
  `_preload_db_lkg_cache()` ([background.py:2521](backend/api/background.py#L2521)). Every conn_service
  restart, which means every deploy, therefore started each account's LKG cold. The new
  `_preload_db_lkg_on_startup()` ([app.py:1162](backend/brokers/service/app.py#L1162)) calls that same
  function, not a copy. It is registered in `create_app()`'s startup hooks
  ([app.py:110](backend/brokers/service/app.py#L110)).
- **Holdings freezes to LKG on a plain exception.** `_fetch_holdings_local()`'s except block
  ([broker_apis.py:1706-1715](backend/brokers/broker_apis.py#L1706)) used to return a bare empty
  frame. It now calls `_lkg_or_fallback("holdings", ...)`, as positions and margins already did. The
  pre-existing test in `test_account_stale_semantics.py` had encoded the bug as expected behaviour. It
  was rewritten, not weakened.
- **One account's construction or enrichment error no longer breaks the batch.**
  `for_all_accounts`'s inner `_per_account()` ([decorators.py:202](backend/shared/helpers/decorators.py#L202))
  called `get_broker(acc)` outside its own try. A `KeyError` or `ValueError` from one misconfigured
  account propagated through `ThreadPoolExecutor.map` and aborted every account in the batch. That
  call now sits in its own try ([decorators.py:208-234](backend/shared/helpers/decorators.py#L208)). It
  returns a `fetch_failed` sentinel for that one account. It deliberately does not reuse the outer
  `raise`, which exists for auth-retry exhaustion. `_enrich_holdings` and `_enrich_positions` are each
  wrapped the same way ([broker_apis.py:1731-1743](backend/brokers/broker_apis.py#L1731),
  [:2437-2450](backend/brokers/broker_apis.py#L2437)) and degrade to `_lkg_or_fallback`.
- **Disabling the last active account no longer raises `IntegrityError`.**
  `_load_active_broker_rows()` ([connections.py:2028](backend/brokers/connections.py#L2028)) re-runs
  `_seed_db_from_yaml()` ([connections.py:2368](backend/brokers/connections.py#L2368)) whenever the
  active set is empty. That is exactly the moment the last active account is disabled. The seed step
  re-INSERTed every `secrets.yaml` account, and `BrokerAccount.account` is unique. It now loads every
  existing code, active or not, and inserts only genuinely new ones
  ([connections.py:2397-2403](backend/brokers/connections.py#L2397)).
- **Enable/disable moved into the navbar health popup.** Only `/admin/brokers` could previously toggle
  `broker_accounts.is_active`. `BrokerHealthBadge.svelte` now toggles it directly
  ([:230-238](frontend/src/lib/BrokerHealthBadge.svelte#L230)), with a confirm, a toast and an
  immediate store refresh. The left-click connection-events log moved to right-click or long-press. It
  is scoped to that row's account through `openActivityModal(tab, account)`
  ([stores.js:1022](frontend/src/lib/stores.js#L1022)). `BrokerAccountHealth.is_active`
  ([health.py:779](backend/api/routes/health.py#L779)) is new.
  - **Never infer enabled state from `state`.** `state` (green, amber, red, inactive) is driven only by
    fetch success and failure history. A disabled account can show any colour. `is_active` must be
    read directly ([BrokerHealthBadge.svelte:89-104](frontend/src/lib/BrokerHealthBadge.svelte#L89)).
- *Complexity cleanup, no behaviour change.* Fixes 4 and 5 pushed `_fetch_holdings_local` to D(24) and
  `_fetch_positions_local` to D(22). Three helpers now carry the shared guard logic:
  `_breaker_guard_frame()` ([broker_apis.py:1597](backend/brokers/broker_apis.py#L1597)),
  `_interval_gate_frame()` ([:1615](backend/brokers/broker_apis.py#L1615)) and `_lkg_or_fallback()`
  ([:1644](backend/brokers/broker_apis.py#L1644)). Both functions are back to C(17) and C(15).
- Tests: `broker/test_watchdog_states.py`; `broker/test_conn_client_degraded_response.py` (12 to 20
  tests); `broker/test_conn_service_lkg_preload_startup.py` (new); `broker/test_holdings_r1_substitution.py`
  (new); `broker/test_token_renewal.py::TestDecoratorGetBrokerResolutionFailureIsolation`;
  `broker/test_positions_r1_substitution.py::TestEnrichmentFailureFreezesToLKG`;
  `broker/test_seed_db_from_yaml.py` (new, against a real SQLite unique constraint).
- **Not fixed — deferred to its own broker-layer task.** If the sole healthy Kite account's WebSocket
  exhausts its ~25-minute Twisted reconnect budget, nothing recovers it intraday. `_started` never
  resets to False. The one admin "recycle" escape hatch forces the reactor dead and triggers a full
  conn_service restart, not a clean reconnect.
- **Not fixed — flagged.** The `?fresh=1` and `skip_ltp` request paths bypass the closed-hours and
  stale-live snapshot fallback during a genuine full outage. No second "ticker-duty-only" flag exists
  separate from `is_active`. The stated need is covered by the all-or-nothing disable.
- **Not fixed — pre-existing, orthogonal.** `holdings.py:_is_full_outage`,
  `order_release.py:_positions_data_unreliable` and `nav.py:_substitute_degraded_frames` still read only
  top-level `.attrs`, never the per-account signal. A mixed batch still hits that gap.
- Invariant: a per-account failure (login, fetch, enrichment or construction) degrades only that
  account. It must never vanish silently or crash the batch. The conn_service wire must carry the same
  failure signal an in-process call would.

**A blocked Kite login must show red, say why, escalate once and recover on re-enable — follow-up to
the six broker-resilience fixes above (2026-11-20; uncommitted this session)** — Live incident:
ZG0790's Kite login was blocked by a Zerodha account-level CAPTCHA challenge for ~8.5 hours. The login
cooloff from `78ee0b1e` was in place, but the surfaces around it were wrong. The health chip stayed
green, the only error text was a bare "400 Bad Request", no alert escalated past Telegram, and the
Alerts tab flooded. Each fix below closes one of those gaps.
- **The health chip stays red during a cooloff.** `_health_heartbeat()`
  ([app.py:364](backend/brokers/service/app.py#L364)) stamped `record_session_ok()` every 90s for every
  Kite account. `KiteConnection` has no `_is_token_expired()`, so the existing token gate never ran. The
  heartbeat now checks `is_login_cooling_off() is True` first and skips the stamp
  ([app.py:410-431](backend/brokers/service/app.py#L410)). The conn_service health payload carries
  `is_cooling_off` and `blocked_until` per Kite account. `merge_kite_cooloff_state()`
  ([broker_apis.py:1280](backend/brokers/broker_apis.py#L1280)) adds them, and `fetch_health_snapshot()`
  calls it ([broker_apis.py:1332](backend/brokers/broker_apis.py#L1332)).
  `_hlth_resolve_state()` ([health.py:866](backend/api/routes/health.py#L866)) returns `red` on
  `is_cooling_off` before the circuit-breaker check and before the last-ok/last-fail race. A cooling-off
  account cannot be green, whatever a recent heartbeat says.
- **A failed login no longer advances the connection timestamp.** `get_kite_conn()`
  ([connections.py:703](backend/brokers/connections.py#L703)) used to stamp `_conn_created_at` before
  the login attempt. One failed login therefore made every later call take the fast path. That path
  returned the stale, tokenless `self.kite` and skipped the cooloff gate for the rest of
  `CONN_RESET_HOURS`. Per the method's own docstring, this is the likely source of the 436 failed
  quote and historical calls in the incident. The new `_mark_conn_fresh()`
  ([connections.py:673](backend/brokers/connections.py#L673)) runs only on confirmed success, at
  [connections.py:746](backend/brokers/connections.py#L746) (cached token still valid) and
  [connections.py:760](backend/brokers/connections.py#L760) (fresh login succeeded).
- **Zerodha's real error text is captured.** `_extract_http_error_message()`
  ([connections.py:342](backend/brokers/connections.py#L342)) resolves in order: the JSON `message` in
  `e.response`, then the first 200 characters of the raw body, then `str(e)`. It feeds the
  `[KITE-LOGIN-COOLOFF]` line and the blocked-alert record. The `retry_kite_conn` exhaustion line now
  includes the last exception's text ([decorators.py:89-93](backend/shared/helpers/decorators.py#L89)),
  so the captured message reaches the operator and is not hidden by a generic wrapper phrase.
- **One escalation alert per blocked episode, not per retry.** When the cooloff reaches its 1800s cap
  ([connections.py:846](backend/brokers/connections.py#L846)), `_attempt_login_with_cooloff()` logs one
  ERROR through `_DISPATCH_LOGGER`. It carries `alert_event="broker_login_blocked"`,
  `self_alerted=True`, `action_required=True`, `source_name="Broker login"` and the account already
  masked in `extra`. The one-shot flag `_blocked_alert_sent`
  ([connections.py:539](backend/brokers/connections.py#L539)) is set there and cleared on the next
  successful login ([connections.py:891](backend/brokers/connections.py#L891)).
  - The seeded `BROKER_LOGIN_BLOCKED_AGENT` (slug `broker-login-blocked-alert`, critical tier,
    [event_agents.py:2867](backend/api/algo/event_agents.py#L2867)) renders through the dedicated
    `_render_broker_login_blocked` ([event_agents.py:729](backend/api/algo/event_agents.py#L729)). It is
    not the generic `generic_notice` renderer, because that one reads `extra["body"]`, which this
    producer does not set. `SEED_VERSION` goes 11 to 12
    ([event_agents.py:2926](backend/api/algo/event_agents.py#L2926)).
    *Amended 2026-11-27 — the number is stale. `SEED_VERSION` is now 13
    ([event_agents.py:2922](backend/api/algo/event_agents.py#L2922)). The 12→13 bump (commit
    `bba641405`, hash as reported, not re-verified here) seeds `pnl-reconciliation-alert`. See the
    Kite Console and Dhan backfill entries in Key Patterns, above "Things to Avoid".*
  - Channels come from `_PER_SLUG_OVERRIDES` ([alert_routing.py:279](backend/api/algo/alert_routing.py#L279)):
    Telegram, ntfy at urgent priority, and email, all `gate: False`. Routing through `error-alert` was
    rejected because that catch-all is Telegram-only by design, so an 8.5-hour outage never escalated.
  - Deactivating the agent silences this alert. That is the same accepted tradeoff `app_message.py` has.
- **A dedicated exception type, and retries stop for a known cooloff.** `KiteLoginCoolingOff`
  ([errors.py:47](backend/brokers/errors.py#L47)) is a `RuntimeError` subclass. The cooloff gate in
  `get_kite_conn()` raises it ([connections.py:755](backend/brokers/connections.py#L755)) instead of a
  bare `RuntimeError`. `retry_kite_conn` catches it first. It makes one attempt, sleeps for nothing, and
  logs at DEBUG ([decorators.py:52-69](backend/shared/helpers/decorators.py#L52)). Before this, every
  exhausted data fetch during a cooloff logged ERROR, which flooded the Alerts tab. Every other
  exception still gets 3 attempts and an ERROR on exhaustion, unchanged.
- **One shared backoff formula, with a base-value trap pinned by tests.**
  `exponential_backoff_seconds()` ([backoff.py:30](backend/shared/helpers/backoff.py#L30)) computes
  `min(base * 2**attempt, cap)`. A negative attempt is treated as 0. The login cooloff calls it with
  `base=120.0, cap=1800.0` ([connections.py:797](backend/brokers/connections.py#L797)). `retry_kite_conn`
  calls it with `base=1.0, cap=30.0` ([decorators.py:108](backend/shared/helpers/decorators.py#L108)).
  The base is 1.0, not 2.0. The old `min(2 ** attempt, 30)` is base 1. Base 2.0 would double every value
  and is not the same curve. The table-driven parity tests are in
  [test_backoff.py](backend/tests/broker/test_backoff.py).
- **The registry skips a cooling-off Kite broker before calling it.** `PriceBroker._try()`
  ([registry.py:418-422](backend/brokers/registry.py#L418)) checks `_conn.is_login_cooling_off() is True`
  and moves to the next broker. It uses `is True`, not truthiness, for the same `MagicMock` reason as
  the heartbeat. Non-Kite brokers have no `_conn`, so the check is a no-op for them.
  - *Known limitation.* Under conn_service cutover (prod and dev), the registry holds `RemoteBroker`
    stubs with no `_conn` attribute, so this skip is inert. It is correct for direct-mode brokers only.
- **Funds and margins survive a restart in the DB LKG tier, but the path is inert today.**
  `_preload_db_lkg_cache()` ([background.py:2602](backend/api/background.py#L2602)) now also loads
  `kind='funds'` rows, filtered to `exchange='EQUITY'`
  ([background.py:2698](backend/api/background.py#L2698)). The EQUITY-only filter is deliberate. Mapping
  commodity figures onto an equity-shaped margins frame would show wrong numbers.
  - *Known limitation, open follow-up, not fixed.* `daily_snapshot.py` writes both segments under the
    same sentinel `symbol='__seg__'`, so the `daily_book` unique key collapses them. Every `kind='funds'`
    row in prod is `COMMODITY`, and zero EQUITY rows exist. The preload therefore returns nothing until
    the writer collision is fixed. Fix the writer, do not loosen the filter.
- **The audit log no longer decodes gzipped response bodies as text.** `AuditMiddleware` sits outside
  Litestar's `CompressionMiddleware`, so its send wrapper saw gzipped bytes.
  `_audit_make_send_wrapper()` now captures `content-encoding`
  ([audit.py:277](backend/api/audit.py#L277)). `_audit_decode_body()`
  ([audit.py:291](backend/api/audit.py#L291)) gunzips before parsing. A truncated stream returns empty
  bytes, so the summary is omitted, never stored as corrupt text. This matches the root cause in
  `_audit_make_send_wrapper`'s own docstring. About 414 `CharacterNotInRepertoireError` failures hit
  `audit_log` on the incident day.
- **NAV marks itself understated for a disabled account.** `_resolve_conn_keys()`
  ([nav.py:547](backend/api/algo/nav.py#L547)) now cross-references the full `broker_accounts` table. It
  no longer reads only conn_service's live registry, which omits disabled accounts. A new check,
  `_resolve_inactive_db_accounts()` ([nav.py:600](backend/api/algo/nav.py#L600)), keys on
  `BrokerAccount.is_active.is_(False)`. It flags understated when margins has an LKG for a disabled
  account but positions and holdings were never fetched. Margins alone finding data would otherwise
  mask the gap.
- **Re-enabling an account forces an unconditional books refresh.** `update_account()`
  ([brokers.py:549](backend/api/routes/brokers.py#L549)) captures `was_active` before the write. On a
  real False-to-True transition ([brokers.py:568](backend/api/routes/brokers.py#L568)) it spawns
  `_force_refresh_one_account_after_reenable()`
  ([brokers.py:270](backend/api/routes/brokers.py#L270)). The task calls the zero-arg forms:
  `fetch_positions(force_refresh=True)`, `fetch_holdings()` after `_raw_cache_invalidate("holdings")`,
  and `fetch_margins(force_refresh=True)`. The single-account branch is not used, because it bypasses
  the shared cache that every route reads. The refresh covers all accounts, not only the re-enabled
  one, and it bypasses the closed-hours gate on purpose. This is a one-shot operator action, not
  routine polling.
- **The enable/disable confirm matches the app's dialogs.** `BrokerHealthBadge.svelte`
  ([:383](frontend/src/lib/BrokerHealthBadge.svelte#L383)) uses `ConfirmModal` in place of native
  `confirm()`. It is pinned to `--z-confirm-over-drawer` = 20050, a new tier in the documented ladder
  in [app.css](frontend/src/app.css#L321). The tier sits above the drawer tier (20001) and below the
  cheatsheet (20200).
- **A failed health poll shows a stale note.** `_pollBrokerHealth()`
  ([stores.js:1463](frontend/src/lib/stores.js#L1463)) keeps the last good accounts on failure and sets
  `pollStale`. `pollStaleSince` is kept with `??`, so it records the first failure, not a timestamp that
  creeps forward on each retry. The popup footer shows `.bh-footer-stale`
  ([BrokerHealthBadge.svelte:366-371](frontend/src/lib/BrokerHealthBadge.svelte#L366)).
- **"Invalid `api_key` or `access_token`" is an auth failure.** The phrase is in the lowercased
  classifier list in [auth_error.py:22](backend/shared/helpers/auth_error.py#L22). The event is recorded
  as `auth_fail`, not `fetch_fail`. The classifier lives in `auth_error.py`, not `broker_apis.py`.
- **ZG0790 re-enabled on prod.** Verified through the live health route, not only the DB flag:
  `state: green`, a fresh `last_good_at`, and `consecutive_fail_count: 0`.
- *Deploy coupling.* `connections.py`, `registry.py`, `errors.py`, `broker_apis.py` and the conn_service
  files take effect only after a PROD deploy that sets `CONN_TOUCHED`. Dev does not pick them up. See
  Things to Avoid.
- *Not covered by a located test.* No test file was found by name for the `ConfirmModal` swap, the
  `--z-confirm-over-drawer` tier, the stale-poll footer, the registry cooloff skip in `_try()`, or the
  `retry_kite_conn` fail-fast branch. The frontend items need a Playwright spec under the project's
  coverage rule. This is open work.
- Tests (located): `broker/test_backoff.py`; `broker/test_kite_login_cooloff.py` (modified);
  `broker/test_kite_login_error_message.py`; `broker/test_broker_login_cooloff_surface.py`;
  `broker/test_funds_lkg_preload.py`; `test_broker_login_blocked_alert.py`;
  `test_health_login_cooloff_override.py`; `test_audit_gzip_encoding_fix.py`;
  `test_nav_resolve_conn_keys_db_crossref.py`; `test_broker_update_account_force_refresh.py`.
- Invariant: a blocked login is never shown as healthy, and its real cause reaches the operator. It
  escalates once per episode through a dedicated, routed alert. Retries never hammer a known cooloff.
  A re-enabled account is refreshed on the spot. A funds or margins gap is always reported, never
  silently passed as current.

**`secrets.yaml` edits to an existing broker account are a silent no-op — the database is the
live source of truth for credentials (2026-11-20; incident, ZJ6294 `Invalid checksum`)** — Account
ZJ6294's Kite login began failing intermittently with `Invalid checksum` at `generate_session()`. Hours
of debugging followed. The `api_secret` in `secrets.yaml` was edited and reverted several times, with a
`ramboq_conn` restart after each change, and nothing changed. The root cause was that the running system
never read `secrets.yaml` for that account at all.
- **Live credentials come from the table.** `Connections.rebuild_from_db()`
  ([connections.py:2105](backend/brokers/connections.py#L2105)) loads active `broker_accounts` rows
  through `_load_active_broker_rows()` ([connections.py:2225](backend/brokers/connections.py#L2225)).
  `_build_kite_conn()` ([connections.py:2428](backend/brokers/connections.py#L2428)) decrypts
  `api_secret_enc`, `password_enc` and `totp_token_enc` from the row. It builds a `KiteConnection` from
  that. The YAML is not consulted for an account that already has a row.
- **YAML is read only for first-time seeding.** `_seed_db_from_yaml()`
  ([connections.py:2565](backend/brokers/connections.py#L2565)) inserts only codes absent from the table.
  It logs `skipped re-seeding ... already present` at INFO and never updates an existing row. So a
  rotation written into `secrets.yaml` for a live account has no effect. Nothing warns that the file and
  the table now disagree.
- **Confirmed empirically.** A read-only check decrypted ZJ6294's stored `api_secret_enc` and compared
  hashes only, never printing the value. It matched the pre-rotation secret. That showed the table still
  held the stale credential, despite every YAML edit that day.
- **The fix that worked.** The new secret was applied through `PATCH /api/admin/brokers/ZJ6294`
  ([brokers.py](backend/api/routes/brokers.py)). That encrypts the value, writes the row, and calls
  `_reload_connections()`. A follow-up decrypt-and-hash check confirmed the table held the new value, and
  the connection recovered.
- **What `secrets.yaml` still does.** It remains necessary for secrets that cannot live in the database.
  Examples are `db_user`/`db_password` (you cannot store the credential needed to reach the database in
  that database), `admin_password`, `cookie_secret`, third-party API keys, SMTP/Telegram/ntfy credentials,
  MCP login and postback tokens. For broker accounts its only remaining role is the one-time seed for a
  fresh environment, such as a new deploy, disaster recovery or a new dev setup.
- **Drift check, shipped.** `run_credential_drift_check()`
  ([`credential_drift_check.py`](backend/brokers/credential_drift_check.py)) runs once at
  `conn_service` startup, registered via `_check_credential_drift_on_startup()`
  ([`service/app.py`](backend/brokers/service/app.py), in `on_startup=[...]` immediately after
  `_preload_db_lkg_on_startup`). It reads every `broker_accounts` row (active and inactive — an
  existing row of either state already makes the matching YAML entry inert) and compares, per
  broker: Kite and Dhan on `api_key` (plain) + `api_secret` (vs decrypted `api_secret_enc`); Groww
  on `api_key` + `totp_token` (vs decrypted `totp_token_enc` — Groww's builder never reads
  `api_secret_enc`, since its approval-secret flow was retired, so `api_secret` is deliberately not
  compared for it). Low-entropy secrets (Dhan's trading PIN, Kite/Dhan `totp_token`) are deliberately
  excluded, since a 12-hex SHA-256 prefix could meaningfully narrow a brute-force guess on a
  short/low-entropy value; only high-entropy strings are hashed and compared. A YAML field that is
  absent or empty is never compared. On a mismatch it logs, at WARNING, one line per account per
  field:
  `[CREDENTIAL-DRIFT] {masked_account}: secrets.yaml and the database disagree on {field}. The
  database is authoritative for an existing account — this YAML value is being silently ignored. To
  update credentials for an existing account, use PATCH /api/admin/brokers/{masked_account} (or the
  /admin/brokers UI), not secrets.yaml. yaml={hash12} db={hash12}` — never the raw secret, only a
  12-hex hash prefix per side. A decrypt failure on one field logs its own WARNING and the check
  continues; a DB-read failure degrades to one WARNING and skips the whole check for that boot. It
  never raises, never blocks `_start_kite_ticker` or any other startup hook, and never auto-corrects
  either side. Tests: `backend/tests/broker/test_credential_drift_check.py` (14 cases).
- **Operator rule.** For an account that already exists, rotate credentials with
  `PATCH /api/admin/brokers/{account}` or the `/admin/brokers` UI. Never edit `secrets.yaml` for that
  account, because the edit has no effect on the running system.
- Invariant: for an existing broker account, the `broker_accounts` row is authoritative for credentials.
  A `secrets.yaml` change to that account is not applied and must never be assumed to be. The
  seed step only ever inserts codes absent from the table.

**Re-enabling a connection during closed hours now also refreshes the frozen snapshot, not just the
live cache (2026-11-20, same day, found live right after the fix above shipped)** — F12 (the
forced-refresh-on-re-enable fix, see the entry above) correctly busts and re-fetches the live
broker-layer SSOT cache, confirmed via a real `GET /internal/positions?force=1` firing right after a
live re-enable PATCH. But the closed-hours display routes never read that cache at all —
`closed_hours_or_broker()` serves the frozen `daily_book` row exclusively whenever the market is
closed, by design (see "Closed-hours route gate" above). So a freshly-fetched live cache was
invisible to the operator the whole time the market stayed closed, reproducing the exact stale-data
symptom F12 was built to fix. Confirmed live: ZG0790's own `daily_book` row stayed dated 2026-11-19
through two full re-enable cycles before this fix.
- **The naive fix would have reproduced a worse, already-documented incident.** `session_date_of(now)`
  advances to a new session date at every 08:00 IST boundary regardless of whether that date is a
  real trading day. A bare `snapshot_daily_book(accounts=[account])` called past midnight into a
  Saturday (exactly when this was tested) would write a row dated Saturday — the same mechanism
  `background.py:_task_closed_hours_refresh`'s own docstring already documents as a real prior
  incident: a Saturday-dated row became `latest_batch` in `_positions_snapshot()`'s per-account
  baseline query, collapsing NavStrip's Day P&L to `(Saturday LTP − Friday LTP) = 0` system-wide.
- **The fix.** `snapshot_daily_book()` ([`daily_snapshot.py:1389`](backend/api/algo/daily_snapshot.py#L1389))
  gained an `accounts: Optional[list[str]] = None` parameter — default `None` is byte-identical to
  the existing all-accounts behavior (the function's own pre-existing local variable, also named
  `accounts`, was renamed to `_loaded_accounts_list` so it could no longer silently shadow the new
  parameter). `_force_refresh_one_account_after_reenable()` ([`brokers.py`](backend/api/routes/brokers.py))
  calls three new helpers after its live fetch completes:
  - `_last_completed_trading_session_date(now_ist)` — the floor-walk guard against the Saturday-row
    risk above. Mirrors `positions.py`'s own existing floor-walk pattern (`fetch_holidays("NSE")` +
    `is_trading_day()`, 10-iteration bound) rather than reusing bare `session_date_of()`.
  - `_daily_book_row_exists(account, target_date)` — skip-write guard. Two reasons: never overwrite an
    already-correct EOD row, and never let a stray extra row satisfy
    `background.py:_pcf_eod_already_fired_today`'s existence check, which carries no account filter
    and would otherwise make the system believe the real EOD already ran for every other account too.
  - `_snapshot_books_if_closed(account, masked)` — orchestrates: gates on
    `snapshot_gate._any_segment_open()` (the exact function `closed_hours_or_broker()` itself calls,
    so this can never disagree with the route gate about market state), skips entirely if open,
    floor-walks the date, skips if a row already exists, otherwise calls
    `snapshot_daily_book(target_date=<floor-walked date>, accounts=[account], market_open=False)` —
    no `settled` kwarg (that flag is for the real EOD `close_settled` event only). `market_open=False`
    matches `routes/admin.py:trigger_pnl_snapshot`'s own resolved value for a confirmed-closed call,
    and correctly skips the orphan-position-prune step, which is unsafe for a late/off-hours fetch
    (see the 2026-11-05 incident this file documents elsewhere).
  - `_fetch_account_data` (the function `snapshot_daily_book` uses) calls `broker.holdings()`/
    `broker.positions()` directly — the raw per-account adapter methods, not the LKG-substituting
    `broker_apis.fetch_*` wrappers — so this write can never launder stale data back in under a fresh
    timestamp; a failure there returns `[]`, never a last-known-good substitute.
  - The fire-and-forget refresh task is now held in a module-level set (discarded via
    `add_done_callback`) instead of a bare `create_task()` — it runs for several real seconds (three
    broker round-trips plus a conditional DB write), so the bare form risked garbage collection mid-run
    once the request handler returned.
- **Known residual, flagged not fixed.** The holdings display route's closed-hours gate checks NSE
  specifically. An account re-enabled in the 15:30–23:30 IST window on a weekday (NSE closed, MCX
  still open) reads `_any_segment_open() == True`, so this snapshot write is skipped on the assumption
  the live path covers it — but holdings specifically may still show stale data in that exact window
  if its own live route also gates on NSE-only closed-hours logic. This interaction has not been
  traced fully.
- This fix lives entirely in the main API process (`backend/api/routes/brokers.py` +
  `backend/api/algo/daily_snapshot.py`) — unlike the broker-layer fixes above, it does not need
  `CONN_TOUCHED`/a conn_service restart; a normal API-only deploy picks it up.
- Tests: `test_broker_update_account_force_refresh.py` (`TestLastCompletedTradingSessionDate`,
  `TestDailyBookRowExists`, `TestSnapshotBooksIfClosed`), `test_daily_snapshot.py`
  (`TestSnapshotDailyBookAccountsScoping`, confirms `accounts=None` still processes every account and
  `accounts=["X"]` processes only X).
- Invariant: re-enabling a connection during closed hours produces one new `daily_book` row for that
  one account, dated the last real completed trading session — never a weekend/holiday date, never
  touching any other account's snapshot, and never written twice for the same session.

**Execution mode resets to LIVE on admin/designated prod login (2026-11-02; commit `c7e66df7`)** — A
forgotten Paper or Shadow toggle from a prior session no longer carries into a new one. On a successful
prod `login` for role `admin` or `designated` ([`auth.py:855`](backend/api/routes/auth.py#L855)), the
handler calls `reset_to_live_mode(reason=f"login by {username}")`
([`execution.py:228`](backend/api/routes/execution.py#L228)). The reason becomes the settings-history
description. Dev has no `live` mode (`_DEV_MODES`, [`execution.py:47`](backend/api/routes/execution.py#L47)),
so the reset is prod-only. Trader, risk and partner logins never trigger it, and those roles cannot see
the mode picker. The privilege boundary matches `admin_guard` on the mode-control endpoints.
- `reset_to_live_mode()` is the same code the navbar's `live` branch in `set_mode` runs
  ([`execution.py:174`](backend/api/routes/execution.py#L174)), extracted so both call sites share it.
- Driver stop runs BEFORE the settings writes. A sim driver's `stop()` calls `_revert_settings()`
  ([`sim/driver.py`](backend/api/algo/sim/driver.py)), which can restore a setting into the cache.
  Writing the flags first would let that revert undo the reset.
- The login call is best-effort: try/except with a warning log. It never blocks a successful login.
- Intended side effect: an admin/designated login also stops a sim or replay run that a different
  operator started in another session. That run's open sim orders are cancelled with cancel source
  `sim_stop`.
- Invariant: a privileged prod login always lands in LIVE, and the login itself never fails on this reset.

**Closed-hours route gate** — `closed_hours_or_broker()` in `snapshot_gate.py` CANONICAL gate. 
Invariant: `broker_fn` NEVER called when closed. Returns source tags: `'live'` / `'snapshot'` / 
`'snapshot-fallback'`. Every new data route MUST use. Tests patch `_any_segment_open()`.

**Firm NAV (`/api/auth/firm-nav`, PUBLIC unauthenticated) was the one call chain with NO
closed-hours gate — live-reported repeated kite.positions/holdings 502s on a closed Saturday
(2026-10-30 fix)** — `compute_firm_nav()`'s `_fetch_funds_phase`/`_fetch_holdings_phase`
(`backend/api/algo/nav.py`) already had closed-hours branches; `_fetch_positions_phase` did
not — it called `broker_apis.fetch_positions()` unconditionally on every call. Behind only a
30s TTL cache (`auth.py:_NAV_CACHE`) on a PUBLIC route needing no login, this meant any site
visitor (or a crawler/uptime monitor) triggered a real broker round-trip roughly every 30s, 24/7,
including closed weekends and holidays. Separately, `auth.py:_compute_firm_nav()` ran its OWN
redundant direct fetch (`_fetch_holdings_direct`/`_fetch_positions_direct` via a `ThreadPoolExecutor`)
UNCONDITIONALLY, before even checking `_any_segment_open()` — the open/closed branch only decided
which FORMULA to apply to data that had already been fetched regardless. Fixed: (1)
`_fetch_positions_phase` gained the same `_any_segment_open()` gate + a new
`_fetch_positions_from_snapshot()` (reuses `positions.py:_positions_snapshot()`, the same SSOT
`/api/positions` itself serves when closed) — mirrors `_fetch_holdings_phase`/`_fetch_holdings_from_snapshot`.
(2) `_compute_firm_nav()`'s direct fetch now runs ONLY on the one branch that actually consumes
it (`_intraday_equity` empty AND a segment genuinely open, i.e. `_auth_nav_live_session_fallback`'s
own branch). (3) The closed-hours branch's last-resort "both snapshot readers also failed" case
(a real, already-tested design — cold start / DB outage) is preserved but made LAZY:
`_auth_nav_legacy_broker_fallback()` does the direct fetch only when actually reached, which in
steady-state operation (a real snapshot exists) is never. Positions span both NSE and MCX, so
`_fetch_positions_phase` uses `_any_segment_open()` (not the NSE-only `is_exchange_closed_now("NSE")`
check `_fetch_holdings_phase` uses — holdings are equity-only). Invariant: no leg of the public
firm-NAV call chain may call the live broker while every segment is closed and a real snapshot
exists; a broker call there is reached only as a genuine last resort, never as the default path.
Tests: `test_nav_degraded_fetch_freeze.py::TestPositionsPhaseMarketHoursGate`,
`test_auth_nav_off_hours_baseline_diff.py` (strengthened to assert
`_fetch_holdings_direct`/`_fetch_positions_direct` are never called when closed).

**Staleness indicator freeze rule — any degraded/failed fetch must freeze to last-known-good** (2026-09, fixes A1–A4 + B-C) — When any broker data fetch degrades or fails (not just market-close), ALL downstream consumers must show the last-known-good cached value with explicit staleness marking, never silently collapse to 0/blank. Root cause was `backend/brokers/client/sync.py:_fetch_per_account` (A1, lines 51–91) treating HTTP 200 with `accounts=[]` + `errors: [...]` (a genuine failure masked as empty) identically to a real empty-book result. Fix chain: (1) `sync.py:_failed_sentinel()` (lines 42–48) + the `payload.errors` check (lines 77–82) surfaces all degraded responses. (2) `backend/api/routes/positions.py:_is_positions_outage()` (lines 625–651) detects both "all per-account failed" AND "empty list with configured accounts" cases, treating both as outages (A2). (3) `_accounts_flagged_stale()` (lines 654–677) collects stale/failed account codes and passes them to `PositionsResponse.stale_accounts` (line 934, 1021). (4) Frontend `dataStore.svelte.js` (line 135, documented 121–134) adds a `meta` extractor to preserve stale_accounts + source tags across the fetch–parse boundary; consumers (`PositionStrip`, `portfolioStore`) check the metadata to decide between "show last-good + stale badge" (degraded) vs. "show real 0" (confirmed empty). (5) Stale accounts render with CSS class `row-account-stale` (app.css:819–831) — slate desaturation + diagonal hatch — matching the existing `STALE@HH:MM` badge (pulseColumns.js:417). Invariant: any response carrying `stale_accounts` or `source='snapshot-fallback'` is never written to Tier 2 (localStorage) to prevent next page load from poisoning the cache with a masked-failure value. See memory `feedback_market_close_snapshot`.

**Cross-account aggregates must not freeze on single-account degradation (2026-09-29,
commit bc7526f9)** — The freeze-to-LKG rule applies per-account at the backend
(`_stale_substitute_frame` per account) but the FRONTEND must implement
include-not-exclude aggregation: margin/cash totals sum every non-TOTAL row ACTUALLY
PRESENT in the data (including stale accounts with substituted last-known-good values),
never freezing the entire cross-account total to a remembered scalar when one account
goes stale. Old design: degraded account → remembered scalar frozen → whole total
becomes zero on page-load if any early poll is degraded. New design: sum all rows; a
missing/absent account simply contributes nothing, yielding a partial total. Returns
`null` only when `fundRows` itself is null/empty (genuinely unknown, no poll ever
landed). Implementation: `fundsAggregate.js` helpers (`sumMarginAvail`, `sumMarginTotal`,
`sumLiveCashTotal`) loop every non-TOTAL row and sum what's there; `PositionStrip.svelte`
`fmtMoney()` renders `null → '—'`. Invariant: a per-account stale flag never blocks
the cross-account aggregate or causes a false 0.

**Reactive safety (state_unsafe_mutation prevention)** — Never call `get(store)` directly inside `$derived(...)`. Always wrap in `untrack()` or use `safeRead(store)` from `frontend/src/lib/utils/safeRead.js`. For symbol data, use `liveSnap(sym)` from `symbolStore.svelte.js`. The `state_referenced_locally` compiler warning surfaces these at build time — do NOT suppress it globally; add per-line `svelte-ignore state_referenced_locally` with a one-line justification comment at each suppression site.

**Module-level fetch caches must never cache a failure as a truthy empty result (2026-09-30, commit 85ca09f5)** — `frontend/src/lib/data/templates.js:loadOrderTemplates()` used `if (_templates) return _templates;` to memoize a module-level fetch. An empty array (`[]`) is truthy in JS, so the very first time the fetch failed (a transient auth-token-not-yet-attached race very early in page load, or a momentary network blip) the catch block's `_templates = []` got returned as the cached value forever after — no retry, ever, for the rest of that browser tab's session, regardless of how many components remounted or re-called the loader. This silently broke `TemplateBar.svelte`'s Chain-tab toggle (gated on `_templates.length > 0`) for a real operator session while automated Playwright tests (whose auth fixture pre-seeds a valid token before navigation, avoiding the race) never reproduced it — a two-stage debug bypass (temporarily disconnecting the button's own logic, then the mount gate one level up) was needed to rule out both before finding the actual cache-layer bug. Root-cause diagnosis pattern worth reusing: "works in fresh automated test runs, doesn't work in a real persistent browser session even after clearing cache" points at in-memory module state surviving across soft-navigation/re-renders within the same tab, not at HTTP/site-data caching (which "clear cache" UI usually addresses) and not at the component's own render logic. Fix: on a thrown exception, leave the module-level cache variable at its initial unset value (`null`, not `[]`) so the next caller genuinely retries; only a real successful response (including a genuinely-empty one) is cached. Invariant: a module-level "fetch once, cache forever" pattern must distinguish "fetch failed" from "fetch succeeded with nothing" — only the latter is a valid, cacheable answer.

**Broker auth health badge** — `BrokerHealthBadge.svelte` (admin/designated navbar, polls 30s 
via `visibleInterval`). State: green (last_good < 5min), amber (stale), red (last_fail > last_ok). 
Worst state drives color. Click opens per-account modal.

**Ticker idle badge on non-trading days — status-only refresh (2026-10-24; commits `0410c7e3`,
`a252883c`)** — The calendar-gated idle state lives in `_TICKER_CALENDAR_STATE`
([background.py:3764](backend/api/background.py#L3764)). Its only writers were the connect paths,
and all of them run inside 08:00–23:30 IST. Outside that window, or after a restart until the next
in-window tick, the state stayed unset. `get_ticker_calendar_status()` then reported not-idle, and
the badge showed green on a confirmed closed day. Fix: `_ticker_calendar_refresh_idle_status(today)`
([background.py:3980](backend/api/background.py#L3980)) is a status-only helper that can run at any
hour. It takes no `do_connect` parameter, so it cannot connect by construction. It is hooked into
the ticker-watchdog loop, which already runs at all hours. On an OPEN or UNKNOWN verdict it leaves
state alone. "Trading day, not yet connected" must never show as idle.
- **Frontend.** The per-account circles and status text in the popup now respect idle too, not just
  the top-level banner. `brokerAccountDisplayState(state, tickerIdle)`
  ([brokerHealthState.js:116](frontend/src/lib/data/brokerHealthState.js#L116)) keeps the
  red > idle > amber > green precedence, so a genuinely failed account is never masked as idle.
- Tests: `backend/tests/test_ticker_calendar_gate.py` (status-only block),
  `frontend/src/lib/__tests__/data/brokerHealthState.test.js`.
- Invariant: a closed-day idle state comes from the calendar at any hour. A connected or failed
  account is never displayed as idle.
- *Amended 2026-10-28 — explicit clear at 23:31.* `_snapshot_stop_ticker()`
  ([background.py:3315](backend/api/background.py#L3315)) now marks `_TICKER_CALENDAR_STATE` as
  `connected=False, idle=True` in a `finally` ([:3363](backend/api/background.py#L3363)) at the
  23:31 stop. It no longer waits for the midnight date rollover. Before this, the connected flag
  stayed set for about 29 minutes after the real stop, and `ticker_connected_today()` reported a
  connection that no longer existed. Invariant: a stopped ticker is never reported as connected.

**Snapshot freshness checker — `check_stale_snapshots.py` config and DSN (2026-10-24; commit
`b753b0c8`)** — The "never blank during closed hours" check
([scripts/check_stale_snapshots.py](scripts/check_stale_snapshots.py)) appeared to skip on every
real server. Three defects, all fixed.
- **YAML parsing.** A hand-rolled `_load_yaml_simple` treated `#` as a comment even mid-value. A DB
  password containing `#` was truncated, so auth failed and the script's exit code 3 ("DB
  unreachable, expected on local dev") hid a real on-server bug. Replaced with `yaml.safe_load()`.
- **DSN construction.** `_build_dsn()` spliced the raw password into a `postgresql://` URL. `#` then
  starts a URL fragment, which truncated the DSN a second, independent way. `user` and `password` are
  now `urllib.parse.quote(..., safe="")`.
- **Nav surface column.** The `_SURFACES` nav query used a nonexistent `date` column. It now uses
  `NavDaily.as_of_date`. Before this, the check reported `MISSING — column "date" does not exist`.
- Both YAML and DSN fixes were live-verified on prod and dev. Each server file was restored byte-exact
  afterward, confirmed by md5sum.
- Tests: `backend/tests/test_check_stale_snapshots_yaml.py`.
- Invariant: a freshness check must never classify a config-parse or DSN-construction defect as the
  expected "DB unreachable" exit.

**Agent action-dispatch SSOT (2026-10-08; `emit_log`→`log` rename + `help` added 2026-10-23)** —
`_LIVE_ACTION_HANDLERS`/`_NOOP_ACTION_HANDLERS`
in `backend/api/algo/actions.py` are the explicit, sole action-dispatch tables — real broker
actions route through `_dispatch_live_action()` to `_action_live_*` functions in
`actions_live.py`; non-broker noops (`monitor_order`/`deactivate_agent`/`set_flag`/`log`/`help`/`send_summary`/
`send_market_status`) route through `_al_run_noop_handler()`. The DSL token `log` (dispatch key,
renamed from `emit_log` 2026-10-23 — see the dedicated entry below) still resolves to the
Python function `emit_log` (unchanged name — a dispatch table's dotted resolver path doesn't
have to match its DSL token string). `help` resolves to `help_lookup` (named to avoid
colliding with the Python builtin). `GrammarRegistry`'s `actions` table
(`grammar_registry.py`) is catalog metadata only — token name + `params_schema` — and is never
live-dispatched (`REGISTRY.action()` has zero callers); `routes/grammar.py` only reads
`len(REGISTRY.actions)` for an admin stats count. The `grammar_tokens` DB rows' own
`params_schema`/`description` columns (distinct from the in-memory `REGISTRY.actions` dict)
are what `agent_ai.py`'s Lab-chat agent-builder is designed to read via `_grammar_snapshot()`
to describe available actions to the operator. The 7 dead `_log_invoke()`-only
grammar-resolver stub functions that used to seed this table's `resolver` field
(`place_order`/`modify_order`/`cancel_order`/`cancel_all_orders`/`chase_close_positions`/
`expiry_auto_close`/`close_position`) were deleted from `actions.py`, and the matching
`resolver:` lines in `backend/config/grammars/agent_grammar.yaml` set to explicit `resolver:
null` (NOT deleted — an absent key leaves `seed_grammar_tokens()`'s upsert, which does
`spec.get('resolver', row.resolver)`, preserving an already-deployed DB row's stale dotted-path
string forever; an explicit `null` makes the upsert overwrite it with `None`). `_load_action`
degrades gracefully to `fn: None` when `resolver` is falsy, so `REGISTRY.actions` for these 7
tokens is `{token: {"fn": None, "params_schema": {...}}}` on both fresh and already-seeded
databases.

**`emit_log`→`log` rename, new `priority` param, `help` action, structural DEBUG exemption
(2026-10-23, items 3/5/7 of the grammar-unification plan)** — Three linked changes, all in
`backend/api/algo/actions.py`, `grammar_registry.py`, `event_agents.py`,
`backend/config/grammars/agent_grammar.yaml`.
- **Rename.** The DSL token `emit_log` → `log` (operator wants simple/small DSL words).
  Confirmed via live DB check on both prod (`ramboq`) and dev (`ramboq_dev`): zero existing
  `Agent` rows referenced `emit_log` in their compiled JSON, so this was a clean rename — no
  migration script, no backward-compat dispatch alias. `_NOOP_ACTION_HANDLERS`'s dispatch KEY
  changed from `"emit_log"` to `"log"`; the Python resolver function kept its original name
  `emit_log` (`_HandlerRef(__name__, "emit_log", True)`), same precedent as `help`/`help_lookup`
  below — a dotted resolver path never has to match its DSL token string.
- **New `priority` param on `log`.** `log`'s `params_schema` grew an optional `priority` field
  (`low`/`default`/`high`/`urgent`, reusing `alert_utils._TIER_TO_NTFY_PRIORITY`'s own
  vocabulary, not a new one) and its `level` enum grew `critical`. `emit_log()` threads
  `priority` into the log call's `extra` dict (`extra={"priority": priority}`) ONLY when set —
  every pre-existing caller with no `priority` param gets the exact same single-positional-arg
  logger call as before, zero regression. This is the same `extra`-dict threading mechanism
  `agent_engine.py:_v2_send_rich_alert()` already uses for `tier` (see the "Rich-alert ntfy
  priority" entry above). `event_agents.py:_rec_tracked_ntfy_priority()` now checks an explicit
  `rec["extra"]["priority"]` FIRST, before falling back to the pre-existing tier-derived
  resolution — a hand-typed `log(level=..., priority=..., message=...)` call's explicit
  priority overrides the matching `kind='event'` agent's own tier default. `debug(x)`'s
  compiled sugar never sets `priority` — confirmed: it compiles to `log(level="debug",
  message=...)` and nothing else, one bare argument, no priority/urgency ever.
- **New `help` action.** Read-only catalog introspection — resolver `help_lookup` (named to
  avoid colliding with the Python builtin `help`). `GrammarRegistry.find_tokens(name)` (new
  method) reverse-resolves a token string to every matching `GrammarToken` row — a name can be
  reused across `token_kind`s (e.g. the real live catalog's own `(notify, channel, log)` token,
  pre-existing, and the renamed `(action, action_type, log)` token both share the string
  `"log"`) — every match is returned, never guessed at. For each match, `_help_resolve_callable`
  dispatches to the right `REGISTRY` accessor by `token_kind` (`.metric()`/`.scope()`/`.op()`/
  `.channel()`/`.fmt()`/`.template()`/`.action()`), and `_help_reflect` renders the resolved
  value's `inspect.signature()` and `inspect.getdoc()` — never hiding a missing piece: `None`
  (a dead/unwired resolver) renders explicit "(signature unavailable)"/"(no docstring)"; a
  real but non-callable value (e.g. a notify `template` token's body STRING) renders the
  actual value rather than Python's own misleading `str.__doc__`. Logged at `logger.debug(...)`
  with **no** `extra={"tags": [...], "alert_event": ...}` at all — belt-and-suspenders on top of
  the structural exemption below, not the real protection.
- **Structural DEBUG exemption.** `event_agents.py:_dispatch_agent`'s per-record loop now drops
  any `rec.get("level") == "DEBUG"` record as the FIRST check, before `agent.conditions` is even
  evaluated — applies uniformly to every `kind='event'` agent (seeded AND any future
  operator-authored one), never a hardcoded list. Protects both `help` and bare `debug(x)` from
  ever reaching a real notification channel regardless of what any event agent's own conditions
  claim to match. Verified: `debug(x)`'s compiled sugar calls `logger.debug(...)`, which tags
  `record.levelname == "DEBUG"` (standard Python logging, uppercase) — matches this exemption's
  string compare exactly, no casing gap. Belt-and-suspenders note: `log_store.py`'s
  `LogStoreHandler` is already instantiated at `level=logging.INFO`, so a real DEBUG record
  never reaches `_dispatch_agent`'s `records` list in production today via the normal
  log→`log_events`→dispatch pipeline — this exemption guards `_dispatch_agent` itself against
  any future change to that threshold (or a synthetic record built some other way), not the
  sole protection. Test: `backend/tests/test_help_lookup_action.py::TestDebugExemption` (confirmed
  to fail against pre-fix code — `sent == 1` instead of `0` — before the exemption line was
  added).
- Golden baseline (`backend/tests/golden/agent_grammar_baseline.json`) updated in lockstep at
  the exact same list position as the live YAML — the renamed `log` row, and a newly-inserted
  `help` row immediately before it (right after `set_flag`) — so
  `test_system_tokens_byte_for_byte_equal_to_baseline` stays a real, order-sensitive check.
- Frontend rename status (verified 2026-10-24): the rename has landed in
  `frontend/src/lib/command/grammars/agents.js`. `debug(x)` and `log(...)` compile to
  `type: 'log'`, and no `emit_log` token remains in that file. The backend dispatch table accepts
  ONLY `"log"`, with no alias. Still stale, and not yet updated: test fixtures in
  `frontend/src/lib/__tests__/consoleDispatch.test.js` (e.g. `DO emit_log()`), which no longer
  name a valid token, plus `agentsDecompiler.test.js` fixtures and comments in `LogPanel.svelte`
  (~L355) and `backend/api/algo/events.py` (~L188). Those are follow-up test/comment cleanups.

**Unified agent DSL — one statement vocabulary, `WHEN…DO…` is the only conditional wrapper
(2026-10-23; commits `e509bcf1`, `dbcf77ec`, `cbfa32e2`, `eeb4b478`)** — The Console grammar in
[agents.js](frontend/src/lib/command/grammars/agents.js) has one shared statement vocabulary:
label assignment, `order(...)`, `bracket(...)`, `alert(...)`, `log(...)`, `debug(...)`, `help(...)`,
and any other real action call. Changes from the old 4-clause `GIVEN/WHEN/ALERT/DO` shape:
- **`GIVEN` is removed.** A leading `given` is rejected with a specific error
  ([agents.js:3237](frontend/src/lib/command/grammars/agents.js#L3237)). `given` and `alert` are
  no longer reserved words ([agents.js:680](frontend/src/lib/command/grammars/agents.js#L680)).
- **`ALERT` is not a clause keyword.** `alert(...)` is an ordinary call. It compiles through the
  unchanged `compileAlertClause` machinery, in the preamble or inside `DO`, with identical output.
  The standalone event statement `ALERT log_tag=... render=...` is unchanged.
- **`WHEN ... DO ...` is one optional, paired wrapper.** `WHEN` without `DO`, or `DO` without
  `WHEN`, is a compile error. `DO nop` alone is rejected.
- **The preamble is everything before `WHEN`.** With no `WHEN`, the whole statement is the
  preamble. It is self-delimiting by position and accepts the full shared vocabulary. A
  preamble-only statement is a complete, standalone statement.
- **Compiled JSON gained `preamble: list[dict]`.** Each entry is `{"type":"alert","events":[...]}`
  or `{"type":<action>,"params":{...}}`. The key is omitted when empty. Execution semantics are in
  the preamble entry below.
- **`help(<name>)`** is a read-only catalog lookup, logged at DEBUG. It is the canonical DEBUG-tier
  example, never alert-eligible (see the DEBUG exemption entry above). It is available on the
  Console tab only. The order-scoped CLI mounts reject it through `allowedKinds`.
- **`log(level=..., priority=..., message=...)`** replaces `emit_log`. `priority` is read by a
  matching event agent's dispatch as an ntfy priority override
  ([event_agents.py:593](backend/api/algo/event_agents.py#L593)).

Invariant: there is one vocabulary. Position decides whether a call is gated by a condition
(preamble vs `DO`). Call type decides how often a saved agent's preamble call runs.

**Saved cycle-agent preamble — per-type execution split; side effects once per activation (2026-10-23;
commits `4e6df1ec`, `6aaec581`; P1 safety fix)** — Two execution models now coexist. A bare CLI
statement with no save step runs once, synchronously, at submission (unchanged). A SAVED `Agent`'s
preamble runs inside `run_cycle` through `_cycle_run_preamble()`
([agent_engine.py:3659](backend/api/algo/agent_engine.py#L3659)). It is called from
`_ae_cycle_eval_and_buffer` before the `in_cooldown` short-circuit
([agent_engine.py:4118](backend/api/algo/agent_engine.py#L4118)). Per type:
- **`help`, and `log(level="debug")` (`debug(x)`)** run on every cycle, uncapped, through the normal
  `execute()` path. They make no DB claim.
- **`alert`, and non-debug `log`** run on every cycle but are windowed by the agent's own
  `cooldown_minutes`. The gate is `_cycle_preamble_alert_cooldown_ready()`
  ([agent_engine.py:3423](backend/api/algo/agent_engine.py#L3423)), which claims
  `Agent.preamble_alert_last_fired_at`. It is a separate mechanism from both the ordered-condition
  cooldown and the once-per-activation marker. Sharing either would corrupt one of them.
- **Everything else** (`order`, `place_order`, `close_position`, `cancel_order`, `bracket`, and any
  other action) fires at most once per activation. An atomic `UPDATE ... WHERE preamble_fired_at IS
  NULL` claim runs in `_cycle_claim_preamble_activation()`
  ([agent_engine.py:3518](backend/api/algo/agent_engine.py#L3518)). It is claim-then-fire, so a DB
  failure on the claim fails safe: nothing fires, and the claim is retried next cycle.
- **`bracket`** has no handler in `_LIVE_ACTION_HANDLERS` or `_NOOP_ACTION_HANDLERS`. Its entry logs
  one WARNING per activation and is skipped
  ([agent_engine.py:3647](backend/api/algo/agent_engine.py#L3647)).
- **Activation** means a real inactive/paused → active transition in `_age_set_status`
  ([routes/agents.py:1209-1216](backend/api/routes/agents.py#L1209)). That transition NULLs both
  `preamble_fired_at` and `preamble_alert_last_fired_at`. Re-clicking Activate on an active or
  cooldown agent does not re-arm. Editing an active agent's preamble does not re-arm either. The
  operator must deactivate, then reactivate.
- **Columns.** `Agent.preamble` (JSONB), `preamble_fired_at`, `preamble_alert_last_fired_at`, and
  `has_explicit_alert`, in [models.py](backend/api/models.py). Migrations
  `_migrate_agents_preamble`, `_migrate_agents_preamble_alert_cooldown` and
  `_migrate_agents_has_explicit_alert` ([database.py:1073](backend/api/database.py#L1073),
  [:1096](backend/api/database.py#L1096), [:1114](backend/api/database.py#L1114)) run in `init_db()`.
- **Sim and bypass isolation.** Sim and bypass-schedule runs track the once-bucket and cooldown on
  `alert_state` (`_sim_preamble_fired`, `_sim_preamble_alert_cooldown`), never on the DB columns.
  Replay skips the whole preamble. `actions_sim._replay_paper_trade` writes a `mode='replay'` order
  row for any action type, including `log`/`help`.
- **P1 this fixes.** Before `4e6df1ec`, a saved agent with `order(...)` in its preamble placed a real
  broker order on every cooldown window (30 min default), indefinitely. The direct regression test is
  `test_side_effecting_order_fires_exactly_once_across_multiple_poll_cycles` in
  [test_agent_preamble_execution.py](backend/tests/test_agent_preamble_execution.py).
- **Second guard, same change.** A preamble-only statement compiles its `conditions` to the
  always-true sentinel that scheduled market-open agents use. `_v2_send_rich_alert` fires on every
  match, so without a guard the agent would emit a spurious breach alert each window and burn
  `lifespan_max_fires`. `_cycle_agent_is_preamble_only()`
  ([agent_engine.py:3321](backend/api/algo/agent_engine.py#L3321)) returns before matches are
  buffered. It type-checks `isinstance(preamble, list)`, not truthiness, because an unconfigured
  `MagicMock` auto-vivifies `.preamble`.
- **Known limitations (deliberate):**
  - Replay skips the entire preamble, not only its side-effecting calls.
  - `bracket` in a preamble or `DO` is inert until a real bracket-creation handler exists.
  - Editing an active agent's preamble requires deactivate + reactivate to re-fire one-shot calls.
  - `preamble_fired_at` is written on a successful claim, but it is not exposed through
    `AgentInfo`/`_agent_to_info`. A preamble-only fire does not update `trigger_count` or
    `last_triggered_at`, so `/agents` shows "never fired" after its one-shot order went out.
  - `_age_validate_action_entries` runs on `actions` only
    ([routes/agents.py:1005](backend/api/routes/agents.py#L1005),
    [:1163](backend/api/routes/agents.py#L1163)), never on `preamble`. A raw API or MCP write can
    store an entry the Console compiler would reject. Execution gates (G1/G2, exchange-open,
    preflight) still apply, so this is a validation gap, not an execution-safety gap.
  - MCP's status write `_res_flip_agent_status_db`
    ([routes/lab.py:1141](backend/api/routes/lab.py#L1141)) bypasses `_age_set_status`. An MCP
    re-activation does not re-arm the one-shot. The first activation does, since the column starts
    NULL. This errs toward under-firing.

Invariant: a side-effecting preamble call never fires on a poll cycle. Only a real activation re-arms
it. Notification-shaped preamble entries are rate-limited by the agent's own cooldown. `help` and
`debug(x)` are never rate-limited.

**`has_explicit_alert` — a DO-level `alert(...)` replaces the automatic rich alert; sticky-false
Console round-trip fix (2026-10-23; commits `08bf4340`, `6aaec581`, `b6f56be7`; item 0.C)** —
- **Set only by a real DO-level call.** The frontend sets `has_explicit_alert: true` only when a
  `DO` clause compiles to a real `alert(...)` call (`doResult.events.length > 0`,
  [agents.js:5897](frontend/src/lib/command/grammars/agents.js#L5897)). A preamble-level
  `alert(...)` does NOT set it. A preamble alert is an unconditional notice, not a
  breach-notification override.
- **Engine.** `run_cycle` computes `use_explicit_alert = has_explicit_alert is True and
  bool(agent.events)` ([agent_engine.py:4657-4660](backend/api/algo/agent_engine.py#L4657)). When
  true, `_v2_send_rich_alert()` is skipped, and the normal `events.dispatch()` delivers the agent's
  own events in a generic body. The `bool(agent.events)` guard means a stale `True` with an emptied
  list falls back to the rich alert, not silence. `is True` is used rather than truthiness for the
  same `MagicMock` reason as above.
- **Opt-in.** Every existing row is `false` (server default, backfilled). Pre-existing agents see no
  behavior change.
- **Round-trip hazard, fixed in `b6f56be7`.** `decompileAgent` renders any non-empty `events` list as
  `DO alert(...)`. Seed-shaped agents (every `loss-*` builtin via `_LOSS_AGENT_DEFAULTS`) carry a
  populated `events` list with `has_explicit_alert=false`. Load-edit-save through Console would have
  silently and permanently flipped them to explicit-alert mode, dropping the kind/threshold table
  with no visible text change. `updateConsoleAgent(slug, compiledAgent, rawText, hadExplicitAlert)`
  ([consoleDispatch.js:550](frontend/src/lib/command/consoleDispatch.js#L550)) is therefore
  sticky-false: `hadExplicitAlert === true ? !!compiledAgent.has_explicit_alert : false`.
  `createConsoleAgent` has no existing row to be sticky against, so it trusts the fresh compile.
  The loaded row's value is threaded through `ConsoleTab`'s edit target, the same load-then-diff
  pattern `given` and `preamble` use.
- **Deliberate consequence.** An operator cannot convert an existing seed-style or form-style agent
  into explicit-alert mode through ordinary Console editing. A dedicated "convert" action is a
  future feature.
- **Tier threading (dormant gap, closed).** `_emit_breach_record`
  ([events.py:425](backend/api/algo/events.py#L425)) carries the firing agent's `tier` into its log
  extras ([events.py:461](backend/api/algo/events.py#L461)). The ntfy-priority resolution from
  "Rich-alert ntfy priority" therefore covers the two new dispatch paths, item 0.C and preamble
  alert/log. Those are the first callers that could reach the gap.
- **Deploy coupling** (same convention as the multi-commit entries above). `6aaec581` (the engine
  skips the rich alert) must not ship without `b6f56be7` (sticky-false save). Without it, any Console
  edit of a seed-style `loss-*` agent silently drops its rich kind/threshold alert. `cbfa32e2` (the
  backend accepts only the `log` token) needs `e509bcf1`'s frontend rename. All of these are
  unpushed on `workshop`, so ship the range together.
- Tests: `test_agent_preamble_execution.py::TestHasExplicitAlertStructWiring`, and
  `frontend/src/lib/__tests__/consoleDispatch.test.js` (sticky-false cases).

Invariant: a saved agent's breach-alert channel changes only through an explicit `alert(...)` in its
`DO`. Re-saving a row through Console must never flip `has_explicit_alert` by accident.

**Rich-alert ntfy priority must come from the REAL triggering agent's tier, never hardcoded or from the dispatcher's own (2026-10-16, live operator-reported incident)** —
`backend/api/algo/event_agents.py:RICH_ALERT_AGENT` is the one dispatcher that delivers
telegram/ntfy/email for EVERY agent's alerts in the system (a generic fan-out multiplexer,
itself always `tier="medium"`) — it is NOT the real triggering agent. Its ntfy channel used to
hardcode `"priority": "urgent"` unconditionally. `send_ntfy_alert()` (`alert_utils.py`)
deliberately sends an urgent-priority push 3 TIMES in a row (`send_count = 3 if priority ==
"urgent" else 1`) so a genuinely critical alert isn't missed on a phone in Do-Not-Disturb — the
hardcode meant EVERY alert, including routine info-tier scheduled notifications
(`market-open-nse`/`market-preclose-mcx`), got this treatment. Live symptom: operator saw 3 ntfy
pushes for one "NSE market open" notification. Fix, three pieces: (1) `_v2_send_rich_alert()`
(`agent_engine.py`) now threads the real agent's `tier` into its logged extras (the log record
`RICH_ALERT_AGENT` matches on). (2) `RICH_ALERT_AGENT`'s ntfy channel no longer hardcodes a
priority. (3) `event_agents.py:_dispatch_agent()`'s per-channel loop resolves ntfy priority from
the record's carried-through `tier` (via `_TIER_TO_NTFY_PRIORITY`, now including an explicit
`"info": "low"` entry — it was previously left unmapped on the assumption that falling through to
`send_ntfy_alert`'s own clock-based day/night default was safe; that default is "urgent" for
essentially the whole IST trading day, so an unmapped tier silently got the same 3x treatment) —
only when the channel itself sets no explicit priority, so a future per-channel override still
wins. Any OTHER log-driven event agent whose records don't carry a `tier` (fill/error/
chase_cancel/etc.) is unaffected — falls through exactly as before, using `_send_channel`'s
existing `agent.tier` fallback (correct for those, since each is tied to one real event, not a
generic multiplexer). Tests: `test_alert_golden.py::test_rich_alert_priority_resolved_from_tracked_tier`
(all 5 real tiers, confirmed to fail pre-fix for every tier except critical) +
`test_notification_header_and_priority.py::TestTierToNtfyPriorityMapping`. Invariant: a generic
multiplexer agent (one that renders OTHER agents' alerts) must never use its own tier/hardcoded
priority for a per-record notification — only the real triggering agent's tier.

**Every alert leads with its origin; manual-sentinel classification; two dead alert paths fixed
(2026-10-23; commit `70802eb5`)** — This extends the "Rich-alert ntfy priority" entry above to every
channel (Telegram, ntfy, email). Three defects:
- **Origin was inconsistent across renderers.** Rich/dispatch alerts carried `Agent:` on line 2. Fill
  alerts put `Source: MANUAL OPERATOR ORDER` on line 4. Template guard/attach-fail, chase-cancel,
  partial-GTT and gtt-not-accepted carried no origin at all.
- **The manual sentinel was misclassified on failure.** `_classify_order_origin_label()` checked
  `agent_id is not None`, which does not recognise the manual sentinel. A manual order's FILL alert
  said "manual" while its REJECTION alert said `[Agent]`.
- **Two alert paths were dead.** `_opp_send_cancel_alert()`
  ([`orders.py:802-818`](backend/api/routes/orders.py#L802)) called `send_ntfy_alert(msg)` with one
  positional argument, which bound to `title` and raised `TypeError` inside a fire-and-forget task.
  Every postback CANCELLED alert was silently lost. `background.py` had five calls to
  `_alert_route()`, which no longer exists (`ImportError`). Those covered gtt-asymmetric,
  OCO-sibling, ticker-recovered, ticker-degraded and visitor-report. Two had no try/except, so the
  error reached the ticker watchdog. Two embedded unmasked account numbers.

The fix:
- `resolve_origin(agent_id, agent_name)` ([`alert_utils.py:535`](backend/shared/helpers/alert_utils.py#L535))
  returns the real name, or `"manual"` for a `None` id, the cached manual-sentinel id, or the
  name "Manual operator order". An unresolved real id yields `Agent #{id}`, never `"manual"`.
- `format_notification_header()` ([`alert_utils.py:568`](backend/shared/helpers/alert_utils.py#L568))
  always emits `Agent: {origin}` as line 1, or `Agent: {name} (#{id})` when a real id is present
  ([`:603`](backend/shared/helpers/alert_utils.py#L603)). Every renderer in
  [`event_agents.py`](backend/api/algo/event_agents.py) routes through it, so fill, failure,
  template, chase-cancel, partial-GTT and gtt-not-accepted all lead with origin.
- `_classify_order_origin_label()` ([`alert_utils.py:1017`](backend/shared/helpers/alert_utils.py#L1017))
  uses `resolve_origin()`, so a manual order's fill and failure alerts agree.
- `_opp_send_cancel_alert()` splits title from message, masks the account, and prefixes
  `format_notification_header(None, None)`. The postback fan-out has no agent context, so it
  reads `Agent: manual`.
- The five `background.py` sites moved to the log-record and event-agent pipeline (e.g.
  `TICKER_RECOVERED_AGENT`, [`background.py:6203-6213`](backend/api/background.py#L6203)). The two
  unguarded ones are wrapped in try/except, and account numbers are masked.
- Known imprecision: `_render_error()` ([`event_agents.py:244`](backend/api/algo/event_agents.py#L244))
  is not order-scoped, so a generic ERROR+ log alert reads `Agent: manual`. That is the honest answer
  for a log line with no agent. A caller that attaches a real `agent_id` gets the real name.
- *Amended 2026-10-25 (commit `17a1c85a`) — the line-1 invariant below does not hold for every
  producer.* `generic_notice` bodies (the five `background.py` sites, plus deploy-sync and
  visitor-report) carry no origin line. Summary dispatches were agent-less by design at that date.
  Superseded 2026-11-08: summaries now carry `Source: Market summary` or the firing agent. See "Alert
  message format" below for the verified scope.
- Invariant: origin is always line 1 of every outbound message. A manual order shows the same origin
  on every alert for that order, never `manual` on one and `[Agent]` on another.

**Order display now shows the same "Agent: manual / Agent: {name}" origin every alert already
shows (2026-10-31, operator: "order should have manual as agent, if triggered manually or agent
name if triggered by agent")** — `AlgoOrderInfo` carried a real `agent_id` column
(Sprint 1a/1b-i) and the field's own comment flagged "needed by an upcoming 'Origin' chip fix" — no
order surface actually resolved it to a label before this. `AlgoOrderInfo.agent_origin`
([`orders_helpers.py`](backend/api/routes/orders_helpers.py)) is that label, resolved through the
identical SSOT every alert's own origin line already uses —
`resolve_origin(agent_id, agent_name)` ([`alert_utils.py:570`](backend/shared/helpers/alert_utils.py#L570)) —
so an order's displayed agent can never disagree with that same order's own alert text.
- `_chase_row_to_info()` ([`orders.py:588`](backend/api/routes/orders.py#L588)) is the one
  construction site, computing `resolve_origin(r.agent_id, agent_name_map.get(r.agent_id))`.
  `_fetch_agent_name_map()` ([`orders.py:588`](backend/api/routes/orders.py#L588), just above) is a
  new batch `{agent_id: name}` lookup the two LIVE call sites —
  `GET /algo/recent` (`list_algo_orders`) and `GET /chases/active` (`list_active_chases`) — run once
  per response, so `resolve_origin` resolves a real agent name instead of its generic
  `"Agent #{id}"` fallback. The two draft-only call sites (`/drafts`, `PATCH /drafts/{id}`) pass no
  map at all — a draft's `agent_id` is always `None` (drafts never route through an agent), so
  `resolve_origin` returns `"manual"` with no lookup needed.
- Frontend: a new `agent:` chip on `OrderCard.svelte`, reading `order.agent_origin`. Deliberately a
  SEPARATE chip from the pre-existing `origin:` chip (`order.source`, an unrelated cancel-source
  label — mcp/operator/sim_stop) — the two must never collide on label text.
  `OrderBook.svelte`/`LogPanel.svelte`'s existing chase-field passthrough (the same mechanism that
  already copies `attempts`/`current_limit`/`next_attempt_at` from the algo row onto a broker row
  that wins the merge) now also copies `agent_origin`, so a chased order that has reached the broker
  book still shows its real agent.
- `AlgoOrderInfo.agent_origin` defaults to `"manual"`, never `None`/`""` — every order renders an
  agent chip, unlike the conditional `origin:` chip.
- Tests: `test_order_agent_origin_2026_10_31.py` (resolution precedence, name-map batching),
  `orderCardAgentChip.test.js` (chip markup, label distinctness from `origin:`).
- Invariant: an order's displayed agent and that order's own alert "Agent: ..." line are resolved
  by the identical function and can never disagree.

**Alert routing hygiene — chase re-quote suppression, self-alerted ERROR gate, masking (2026-10-23;
commit `6ba6936e`)** — Four alert-path defects, bundled into one commit: routine chase events paging the
operator, an unscoped ERROR catch-all double-alerting, a silently hidden DB write failure, and an
unmasked account number.
- **A chase's own re-quote CANCELLED no longer fires an urgent push.** Every cancel-and-replace
  produces a broker CANCELLED postback for the superseded order. `_opp_cancel_is_own_chase_requote()`
  ([`orders.py:909`](backend/api/routes/orders.py#L909)) recognises it: the row maps to an AlgoOrder
  that `chase.is_chase_active()` reports as live in this process. `_opp_send_cancel_alert()`
  ([`orders.py:940`](backend/api/routes/orders.py#L940)) gates on that check, so a 30-attempt chase no
  longer produces 30 urgent 3x-repeat pushes (see "Rich-alert ntfy priority" above). Fail-safe: any
  lookup error returns False, which means the alert still fires. A genuine cancel always alerts.
- **ERROR_AGENT no longer double-alerts on errors that already alert.** ERROR_AGENT is a blanket
  catch-all: every `logger.error` matches it. Callers that already fire their own operator alert tag
  the log call with `extra={"self_alerted": True}`. Current callers are chase's max-attempts exhaustion
  ([`chase.py:2333-2341`](backend/api/algo/chase.py#L2333)) and `actions_live.py`'s close-position
  failure path ([`actions_live.py:752-759`](backend/api/algo/actions_live.py#L752)). The gate is
  `_error_agent_self_alerted()` ([`event_agents.py:2031`](backend/api/algo/event_agents.py#L2031)). It
  applies only to ERROR_AGENT, so any other agent keyed on ERROR is unaffected. Note the
  `_render_error()` imprecision above: the `self_alerted` flag does not change how an unscoped ERROR
  line renders.
- **Kite postback DB-write failures are logged at WARNING, not DEBUG.** `_pb_event_kite`'s catch-all
  around the COMPLETE/REJECTED status write hid real failures at the production log level. A failed
  write skips the ledger and template-attach fan-out, and the 5s follow-up only catches the status
  mismatch.
- **Account numbers are masked in every chase-path alert.** One chase alert embedded a raw account
  number. Its source is fixed at the source (`_ch_abort_ambiguous_place_timeout`). Defense in depth
  sits in `order_failure_messages()` ([`alert_utils.py:1045`](backend/shared/helpers/alert_utils.py#L1045)),
  which runs `mask_account_in_text()` on the caller-supplied `error` text before rendering.
- Invariant: a routine, self-resolving chase event never pages the operator. A genuine cancel, error
  or failure always does, and an account number never reaches a channel unmasked.

**generic_notice HTML leak — Telegram showed literal `<b>` tags (2026-10-23; commit `cb9d24d0`)** —
Operator report: visitor-report alerts showed `&lt;b&gt;` text in Telegram (email rendered them
correctly). Root cause: the `generic_notice` renderer, `_render_deploy_sync`
([`event_agents.py:220`](backend/api/algo/event_agents.py#L220), registered at
[`:351`](backend/api/algo/event_agents.py#L351)), returned only `(title, body)` and had no separate
HTML slot. Its body is shared by the agents rendering `generic_notice` (see the `"render":
"generic_notice"` actions at [`event_agents.py:917-964`](backend/api/algo/event_agents.py#L917)). The
visitor-report body is genuine Telegram HTML (`<b>Visitors</b>`). Telegram's escape fallback then
double-escaped those tags. The fix matches the other HTML-capable renderers in the file: the plain
slot (ntfy and the escape fallback) now gets `_html_to_plain(body)`, and Telegram's HTML slot gets
the raw HTML. Tag-free bodies are byte-identical, so the four plain-text callers are unchanged. The five agents that render `generic_notice` are the
same five `background.py` alert sites migrated to the event-agent pipeline in "Every alert leads with
its origin" above.
- *Amended 2026-10-25 (commit `17a1c85a`) — superseded.* Telegram and ntfy are plain text now, so
  no HTML slot is built or sent anywhere in the alert path. The split described above is moot.
  See "Alert message format" below.
Invariant (historical, superseded 2026-10-25): a renderer that takes a body which may contain HTML
must split plain and HTML slots. It must never hand a tagged body to an escape-fallback path.

**Alert channels resolved by a routing tree, not hardcoded per agent; `USER_REGISTERED_AGENT` added (2026-10-24; commits `ec19aa1b`, `42156582`, `9c93dfe9`)** — Seeded event agents (`SEEDED_AGENTS`, [event_agents.py:1303](backend/api/algo/event_agents.py#L1303)) no longer carry a hardcoded `events` channel list. Each carries a `priority` token instead. [alert_routing.py](backend/api/algo/alert_routing.py) resolves the channel set in `resolve_channels()` ([:236](backend/api/algo/alert_routing.py#L236)), first match wins: (1) a `BREACH` record's dynamic `out[4]` channels, read per record; (2) `agent.events` if non-empty ([event_agents.py:609](backend/api/algo/event_agents.py#L609)); (3) a per-slug rule in `_PER_SLUG_OVERRIDES` ([:55](backend/api/algo/alert_routing.py#L55)); (4) a tier rule in `_TIER_DEFAULTS` ([:183](backend/api/algo/alert_routing.py#L183)) keyed on `priority`; (5) `CATCH_ALL_CHANNELS` ([:222](backend/api/algo/alert_routing.py#L222)), logged once per `(name, priority)`. Step 5 is the narrow catch-all for an agent that matched but fits no rule. It is not the condition-level `UNROUTED_ALERT_AGENT` path (§3.13 of ALERT_AGENTS_DESIGN.md).
- Per-slug rows are required, not incidental. The tier table has no `gate: False`. Several agents also deviate from priority in their channel set: `deploy-sync-alert` is `[]` at every tier, `market-summary` and `order-failure-alert` add email, and `agent-alert-rich` adds ntfy and email. This is the Alertmanager shape: specific rules first, general last.
- Empty `events` means "use the tree", not "silence". `if agent_events:` treats `[]` as falsy, so clearing a seeded row's channels in the UI reverts it to the per-slug default. Deactivate the agent to stop it.
- Existing databases keep their stored `events` until a `SEED_VERSION` bump rewrites them ([event_agents.py:1451-1458](backend/api/algo/event_agents.py#L1451)), so step 2 wins and the tree does not apply to them. A fresh database inserts `events=[]` ([:1446-1450](backend/api/algo/event_agents.py#L1446)), so the tree is live there from first boot. Known gap, deferred: `routes/agents.py` still serialises raw `agent.events` ([`_agent_to_info`, :610](backend/api/routes/agents.py#L610); update path, [:1702](backend/api/routes/agents.py#L1702)), so a migrated card on a fresh DB shows no channels. Both serialisers must resolve through `resolve_channels()` before the `SEED_VERSION` bump ships. *(Display half closed 2026-10-24 — see the amendment below.)*
- `USER_REGISTERED_AGENT` ([event_agents.py:1203](backend/api/algo/event_agents.py#L1203)) fixed missing instrumentation, not routing. The registration log line in [routes/auth.py:884](backend/api/routes/auth.py#L884) carried no `tags`/`alert_event`, so nothing could match it. `_registration_alert_extra()` ([auth.py:258](backend/api/routes/auth.py#L258)) supplies them. Adding `auth` to the catalogue would have made the 12 bare `routes/auth.py` calls alert-shaped via `tags_for()`'s logger-name fallback, sending them to the catch-all. Those 12 carry `_AUTH_INTERNAL_TAGS` ([auth.py:215](backend/api/routes/auth.py#L215)), an uncatalogued tag that stops the fallback.
- *Amended 2026-10-24 — routing tree ACTIVATED: `SEED_VERSION` 2→3 (commits `f8cae116`, `be0e14d0`, `e840ca0d`, `d1fd197c`).* [event_agents.py:1307](backend/api/algo/event_agents.py#L1307) bumps `SEED_VERSION` to 3, so the `update` branch now rewrites the 23 seeded `kind='event'` rows' `events` to `[]` on existing databases too, and the tree applies everywhere. Pre-flight: all 23 rows were hash-clean on prod and dev (zero `modified_skip` risk), checked by the new read-only [scripts/alert_seed_audit.py](scripts/alert_seed_audit.py). `AgentInfo.resolved_channels` ([routes/agents.py:160](backend/api/routes/agents.py#L160)) is computed by `_event_agent_resolved_channels()` ([agents.py:631](backend/api/routes/agents.py#L631)) via `alert_routing.resolve_channels()`, gated to `kind == 'event'`. It is ADDITIVE: `events` is never overwritten by the display path, because the Automation Edit button decompiles off `agent.events`, and overloading it would fork a no-op-saved agent off the tree (the `has_explicit_alert` sticky-false class). [automation/+page.svelte](<frontend/src/routes/(algo)/automation/+page.svelte>) reads `resolved_channels` for Alert via / Notify. `AgentInfo.is_builtin_event` ([agents.py:170](backend/api/routes/agents.py#L170)) drives the "Built-in" badge; `delete_agent()` ([agents.py:1599](backend/api/routes/agents.py#L1599)) refuses any seeded event agent with the same 403 as `is_system`, since a deleted seeded row would reappear on restart with its alert dark. `UNROUTED_ALERT_AGENT["events"]` ([event_agents.py:1302](backend/api/algo/event_agents.py#L1302)) is now a per-entry deep copy of `CATCH_ALL_CHANNELS`, not a hand-typed literal; it still bypasses `resolve_channels()` because `CATCH_ALL_CHANNELS` carries `gate: False`. Invariant: the display path never writes `events`, and a seeded event agent cannot be deleted.
- *Amended 2026-10-24 — `agent ai refine` write-back guards.* `_cmd_ai_refine` ([routes/agents.py:2053](backend/api/routes/agents.py#L2053)) reuses the CREATE-path `draft_agent_from_prompt()` → `_clamp_safety` ([agent_ai.py:251](backend/api/algo/agent_ai.py#L251)), which silently forced `paper`, stripped destructive actions and defaulted `lifespan_type` to `one_shot`. Four guards now apply: `trade_mode` is absent from `_AI_REFINE_WRITABLE_FIELDS` ([agents.py:721](backend/api/routes/agents.py#L721)) (commit `d1fd197c`), and a mode-switch instruction is rejected before the LLM call; tree-driven `events` stays excluded; `_clamp_safety` now records its mutations in `AgentDraft.clamp_effects` ([agent_ai.py:65](backend/api/algo/agent_ai.py#L65)), and `_ai_refine_actions_safe_to_write()` ([agents.py:902](backend/api/routes/agents.py#L902)) drops `actions` when the clamp stripped a destructive type the row already has, unless the instruction is about actions; `_ai_refine_lifespan_safe_to_write()` ([agents.py:940](backend/api/routes/agents.py#L940)) keeps a non-`one_shot` row's `lifespan_type` when only the clamp's default would have changed it. Invariant: a refine never removes a destructive action, downgrades lifespan, or flips trade mode unless the instruction names that field; the keyword checks only pick the message, the field and clamp-effect checks are the boundary.
- `Agent.priority` ([models.py:1223](backend/api/models.py#L1223)) is a nullable column with its own idempotent migration (`_migrate_agents_priority`, [database.py:1158](backend/api/database.py#L1158)). It is deliberately excluded from `compute_seed_spec_hash()` ([event_agents.py:1349](backend/api/algo/event_agents.py#L1349)). Hashing it would reclassify every already-seeded row, whose stored hash predates the column, as operator-modified.
- `log(name=..., tags=...)` stores `extra["route_name"]`/`extra["route_tags"]`, not `name`/`tags` ([actions.py:1290](backend/api/algo/actions.py#L1290)). `name` is a reserved `LogRecord` attribute, and `tags` is the structural condition-match key.
- *Amended 2026-10-25 (commit `17a1c85a`) — `deploy-sync-alert` is no longer `[]`.* It routes to the dedicated `telegram_deploy` channel only ([alert_routing.py:117-119](backend/api/algo/alert_routing.py#L117)). See the "Alert message format" entry below. `partial-gtt-alert` and `template-attach-high` gained `telegram` in the same commit.
- Invariant: channel selection lives in `alert_routing.py`, never in a detector agent's spec. Specific rules run before generic ones, and a record that resolves to nothing reaches the catch-all rather than being dropped. An alert must carry explicit `tags` and `alert_event`, so it is never alert-shaped by logger name.
- *Amended 2026-10-25 (commits `7d2b51fc`, `291ae960`) — Alert-channel collapse: 23 seeded event
  agents down to 10. This revisits and partially reverses a 2026-10 6-agent council rejection of a
  flatter version of this same idea (`docs/specs/ALERT_AGENTS_DESIGN.md` §3.9, now marked "PARTIALLY
  REVERSED, see §3.22"). 16 of the 23 `kind='event'` seeded agents (chase-cancel, partial-gtt,
  template-attach ×2, order-failure, order-correction, template-guard, template-attach-fail,
  mcp-ping, gtt-asymmetric, oco-double-fire, ticker-recovered, ticker-degraded, gtt-not-accepted,
  fill, user-registered) are retired from `SEEDED_AGENTS` — deactivated via
  `_retire_collapsed_event_agents()`, never deleted — and replaced by 3 generic channel agents
  (`alert-channel-telegram`/`-ntfy`/`-email`) plus `event_agents.ALERT_EVENT_DISPATCH`, a table
  **derived, never retyped**, from those 16 specs' own `conditions`/`actions` and
  `alert_routing._PER_SLUG_OVERRIDES` rows. Two of the original rejection's four objections
  (one-renderer-per-row, condition duplication) are answered structurally by this derived table;
  the third (per-event Automation-page toggle loss) is an accepted, documented tradeoff — no
  `kind='event'` agent has ever had per-type `trigger_count`/`last_triggered_at` observability to
  lose on top of it (those columns are written only by the cycle-agent path in `agent_engine.py`);
  the fourth (no soak time) no longer applies given the stable period since those four fixes
  landed. `alert_event` survives unchanged in every dispatched record's `extra` dict, so Alerts-tab
  / log-history filtering by type is unaffected even though the Automation page's per-agent toggle
  granularity is not. 7 agents stay dedicated and byte-identical to before: `agent-alert-rich`
  (breach multiplexer), `cycle-breach-alert` (breach render path), `unrouted-alert-catch-all`
  (deliberately bypasses `resolve_channels()` as a last-resort safety net), `deploy-sync-alert` and
  `market-summary` (dedicated `telegram_deploy`/`telegram_info` channels, not generic), `error-alert`
  (a blanket tag-only catch-all with no `alert_event` and its own repeat-gate), and
  `visitor-report-alert` (also dedicated `telegram_info`, found during implementation — it does not
  fit the collapse the way the other 4 `generic_notice` agents do). `SEED_VERSION` 4→5; pre-flight
  (`scripts/alert_seed_audit.py` run against prod and dev live) confirmed all 23 pre-collapse rows
  were hash-clean — zero `modified_skip` risk — before this shipped. `_dispatch_agent()` branches to
  a new `_dispatch_channel_agent()` for any agent whose render action names the internal sentinel
  `"event_table"` and carries a `channel_key`; it sends only that one channel via a new
  `only_channel` param on `_dispatch_record_channels()`, applied AFTER the forced-email
  action-required gate, so a forced email never duplicates across the 3 channel agents for one
  record and never drops to zero either. Full design: `docs/specs/ALERT_AGENTS_DESIGN.md` §3.22.
  Landed on `workshop` only as of this entry — not yet merged to `dev`/`main`, no deploy attempted.
  Invariant: a channel agent never sends a channel absent from its matched event's own verbatim
  list, and `ALERT_EVENT_DISPATCH` is read, never hand-retyped, from the retired specs' own data.

**Alert message format — plain text everywhere, origin line first, dedicated deploy channel, forced email for action-required, Alerts tab merges `alert`-tagged log rows (2026-10-25; commit `17a1c85a`; test-only follow-up `368c98a8`)** — Three standardisation changes and one surface change, all in the alert pipeline.
- **Plain text, no HTML in Telegram or ntfy.** `alert_utils._send_telegram()` ([alert_utils.py:218](backend/shared/helpers/alert_utils.py#L218)) sends no `parse_mode` unless a caller passes one explicitly, and nothing does (payload at [:264-266](backend/shared/helpers/alert_utils.py#L264)). `_send_telegram_info()` ([:276](backend/shared/helpers/alert_utils.py#L276)) never sets one. `dispatch_payload()` builds `telegram_msg` without `<b>`/`<code>` and without `html.escape()` ([:682-685](backend/shared/helpers/alert_utils.py#L682)). The event-path senders `_send_telegram_html` ([event_agents.py:452](backend/api/algo/event_agents.py#L452)) and `_send_telegram_info_html` ([:501](backend/api/algo/event_agents.py#L501)) are now bare pass-throughs. Their `_html` suffix is kept for name stability only. `_html_to_plain()` ([alert_utils.py:319](backend/shared/helpers/alert_utils.py#L319)) has no production caller left. Email keeps its HTML body (`_email_message`).
- **`webhook/notify_deploy.py` is Telegram-only.** Its ntfy send is gone, the email path stays retired ([notify_deploy.py:106-110](webhook/notify_deploy.py#L106)), and no `parse_mode` is sent. Its `tg_body` is plain text ([:77-87](webhook/notify_deploy.py#L77)).
- **Origin line first.** `format_notification_header()` ([alert_utils.py:587](backend/shared/helpers/alert_utils.py#L587)) emits `Agent: {origin}` as line 1, then the dual-tz timestamp. *Amended 2026-11-03 (reverted the 2026-11-02 one-line merge):* Telegram and ntfy put the identity
  on line 1 and the timestamp on line 2 again. See "Alert header layout" below. The
  event renderers that build their own text lead with it: `_render_chase_cancel` ([event_agents.py:94](backend/api/algo/event_agents.py#L94)), `_render_partial_gtt` ([:113](backend/api/algo/event_agents.py#L113)), `_render_template_attach` ([:144](backend/api/algo/event_agents.py#L144)), `_render_order_correction` ([:268](backend/api/algo/event_agents.py#L268)), `_render_gtt_not_accepted` ([:380](backend/api/algo/event_agents.py#L380)) and `_render_error` ([:411](backend/api/algo/event_agents.py#L411)). `_render_order_failure` gets its header from `order_failure_messages()` ([alert_utils.py:1085](backend/shared/helpers/alert_utils.py#L1085), header call at [:1126](backend/shared/helpers/alert_utils.py#L1126)). MCP pings get theirs at the single chokepoint `lab.py` ([routes/lab.py:1141-1143](backend/api/routes/lab.py#L1141)).
  - **Summaries lead with a process or agent identity, not a title line (corrected 2026-11-08; the
    earlier "agent-less by design" wording is superseded).** The scheduled close-summary cron calls
    `send_summary(..., source_type="process", source_name="Market summary")` ([background.py:8725-8730](backend/api/background.py#L8725)),
    so it leads with `Source: Market summary` and no "triggered" phrase. The `send_summary` DSL action
    ([grammar_tokens/action_send_summary.py:35-49](backend/api/algo/grammar_tokens/action_send_summary.py#L35))
    forwards the firing agent's `agent_name`/`agent_id`, so that summary leads with `Agent: {name} (#{id})`.
    Only a `dispatch_payload()` call with neither pair falls back to the title line `… — <dual-tz>`
    ([alert_utils.py:1005-1008](backend/shared/helpers/alert_utils.py#L1005)).
  - **`generic_notice` producers lead with identity when they carry one.** `_render_deploy_sync`
    ([event_agents.py:474](backend/api/algo/event_agents.py#L474)) serves every `generic_notice` agent. It
    prepends `format_notification_header()` when a producer sets an agent pair or `source_type`/`source_name`.
    Only a producer that sets neither stays header-less. The gtt-asymmetric and oco-double-fire producers
    named in earlier revisions no longer exist. Ticker recovered/degraded, visitor report and deploy sync now
    set `source_type="process"` ([background.py:6377](backend/api/background.py#L6377),
    [:6489](backend/api/background.py#L6489), [:6788](backend/api/background.py#L6788),
    [:8563](backend/api/background.py#L8563)).
- **Visitor report is plain text.** The Telegram body is `_summary_text()` ([backend/scripts/visitor_report.py:770](backend/scripts/visitor_report.py#L770)), not the HTML `summary_for_telegram()` builder ([:780](backend/scripts/visitor_report.py#L780)). The 2026-10-23 `generic_notice` HTML leak entry above is therefore moot. Its HTML split no longer exists.
- **`telegram_deploy` channel.** `CHANNELS["telegram_deploy"]` ([event_agents.py:563](backend/api/algo/event_agents.py#L563)) posts through `_send_telegram_deploy_html()` ([:508-523](backend/api/algo/event_agents.py#L508)). It reads secrets `telegram_bot_token_deploy`/`telegram_chat_id_deploy` and falls back to `telegram_bot_token`/`telegram_chat_id`. That is the same credential pair and fallback `notify_deploy.py` already used ([notify_deploy.py:90-91](webhook/notify_deploy.py#L90)). The only rule that names it is `deploy-sync-alert` ([alert_routing.py:117-119](backend/api/algo/alert_routing.py#L117)), with `gate: False`. It is explicitly not the generic `telegram` channel, not ntfy and not email.
- **Two rows gained `telegram`; one did not.** `partial-gtt-alert` ([alert_routing.py:70-73](backend/api/algo/alert_routing.py#L70)) and `template-attach-high` ([:80-83](backend/api/algo/alert_routing.py#L80)) now list `telegram` ahead of ntfy. `gtt-not-accepted-alert` ([:153-155](backend/api/algo/alert_routing.py#L153)) is still ntfy-only.
- **Forced email for action-required records.** `_apply_action_required_email_gate()` ([event_agents.py:854](backend/api/algo/event_agents.py#L854)) mirrors the ntfy gate at [:823](backend/api/algo/event_agents.py#L823). It runs once per record in `_dispatch_record_channels()` ([:685](backend/api/algo/event_agents.py#L685)), before the per-channel ntfy gate. When `extra["action_required"] is True` and the channel list has no `email` entry, it appends `{"channel": "email", "enabled": True, "gate": False}`. It never duplicates an existing entry, and `False` or absent leaves the list untouched.
- **Alerts tab merges `alert`-tagged `LogEvent` rows.** `GET /api/admin/alerts/history` ([routes/alerts.py:222](backend/api/routes/alerts.py#L222)) also selects `LogEvent` rows whose `tags` overlap `["alert"]` ([`_build_log_alert_stmt`, :161](backend/api/routes/alerts.py#L161)). It maps each row to the `AlertEvent` shape via `_log_event_to_alert()` ([:194](backend/api/routes/alerts.py#L194)), so the frontend needs no change. The merge runs only when no `agent_id`, `agent_slug` or `event_type` filter is set ([:297](backend/api/routes/alerts.py#L297)). `sim_mode` is filtered in Python from JSONB `extra`. The two lists are sorted by the real `ts`, never the display string, and truncated to `limit` ([:315](backend/api/routes/alerts.py#L315)).
  - **Id namespacing.** A merged row gets `id = -event.id` ([:201](backend/api/routes/alerts.py#L201)) and `agent_id = 0` ([`_LOG_ALERT_AGENT_ID_SENTINEL`, :50](backend/api/routes/alerts.py#L50)). Negative ids keep `LogEvent`-sourced rows out of the positive `AgentEvent` id space. Neither the code nor the commit message records this reason. The rationale here is the observable effect, not a stated intent.
  - **Which records are tagged.** The additive `alert` catalog token ([agent_grammar.yaml:1534](backend/config/grammars/agent_grammar.yaml#L1534)) is on alert-worthy lines in `fill_notify.py` ([:101](backend/api/algo/fill_notify.py#L101)), `order_poll.py` ([:217](backend/api/algo/order_poll.py#L217)), `template_attach.py` (**REMOVED — Bracket/Template/GTT, T3.1–T3.4, 2026-11** — this file no longer exists), `chase.py` ([:2769](backend/api/algo/chase.py#L2769)), `orders_place.py` ([:1174](backend/api/routes/orders_place.py#L1174)), `lab.py` ([:1144](backend/api/routes/lab.py#L1144)) and `alert_utils.py` ([:1198](backend/shared/helpers/alert_utils.py#L1198)). `rich_alert` and `breach` are deliberately not tagged. Their firings already exist as `AgentEvent` rows, and tagging them would double each one.
  - **Fixed same day, commit `492fd988` — this was NOT just an Alerts-tab visibility gap, it was zero channel delivery.** `alert_utils` is in `_SKIP_PREFIXES` ([log_store.py:29](backend/shared/helpers/log_store.py#L29)). `LogStoreHandler.emit()` returns before queueing when `record.name.startswith(_SKIP_PREFIXES)` ([:217](backend/shared/helpers/log_store.py#L217)). `_send_order_failure_messages()` ([alert_utils.py:1193](backend/shared/helpers/alert_utils.py#L1193)) and `send_summary()` ([:918](backend/shared/helpers/alert_utils.py#L918)) both logged through `alert_utils.py`'s own module `logger` — so their records never reached `log_events`, never reached `event_agents.dispatch()`, and `ORDER_FAILURE_AGENT`/the summary agent could never fire. **Confirmed via git history: zero Telegram/ntfy/email delivery for order failures and market-open/close summaries for ~19 days**, since `_SKIP_PREFIXES` gained this entry on 2026-10-06 (`54860caa`) — three months after `5f0a6d5c` (2026-07-23) had already migrated both functions off direct `_send_telegram()`/`send_email()` calls onto this log-and-dispatch model. The two changes, three months apart, silently combined into this gap; neither commit's own test suite caught it because tests mock the dispatch layer directly rather than exercising the real skip-list end-to-end. Fix: both functions now log through a new `_DISPATCH_LOGGER` ([alert_utils.py:93](backend/shared/helpers/alert_utils.py#L93), name `backend.api.algo.events` — the exact same non-skip-listed logger name `event_agents.py`'s own `_EVENTS_LOGGER` already uses for this identical purpose) instead of the skip-listed `logger`. The skip-list itself is untouched — it still correctly protects this module's genuine internal diagnostics (Redis/Telegram/email send status). Regression test in `test_log_store.py::test_order_failure_and_summary_records_reach_the_queue` attaches a real `LogStoreHandler` to the real logger and proves the record survives `emit()` — not a mocked call. Invariant: any log call meant to trigger event-agent dispatch must use a logger name outside `_SKIP_PREFIXES`; `_DISPATCH_LOGGER`/`_EVENTS_LOGGER` is that one, shared convention — never log-and-dispatch through a module's own skip-listed `logger`.
- Test-only commit `368c98a8` adds [backend/tests/test_alert_agent_dsl_examples.py](backend/tests/test_alert_agent_dsl_examples.py). It is illustrative DSL-to-dispatch fixtures and changes no runtime code.
- Invariant: an outbound Telegram or ntfy message is plain text with no markup. The identity line is line 1 of every event-renderer message. The only header-less fallback is a `dispatch_payload()` call with neither an agent pair nor a process pair. A deploy-sync notice reaches only `telegram_deploy`. An action-required record always reaches email. An Alerts-tab row never collides with an `AgentEvent` id.

**Every alert carries a trailing action-agent + alert-agent tag — "manual"/real agent name, plus
which dispatching agent sent it (2026-10-31, operator: "action agent take actions... alert agent...
sends the notification... add action agent name, and alert agent name in the alert... this should be
ssot functionality")** — Before this, `format_notification_header()`'s existing `Agent: {origin}`
line already identified the ACTION agent (who did the thing — "manual" or a real agent name) and is
left completely unchanged. What was missing: which ALERT agent (the dispatching agent that actually
sent this Telegram/ntfy/email) fired — that identity existed only as internal DB bookkeeping
(`agent.slug`/`agent.name`), never in the rendered text.
- **Injection point.** `_send_channel(ch, out, agent, rec=None)` ([event_agents.py:649](backend/api/algo/event_agents.py#L649))
  — the one place every channel already funnels through, with both `agent` (the dispatching
  alert-agent) and `rec` (the record carrying the real action-agent's `agent_id`/`agent_name` extras)
  in scope. `rec` is a new, backward-compatible optional 4th param — `None` for every pre-existing
  caller/test (no tag, zero behavior change); the one real production call site,
  `_dispatch_record_channels()`, passes the real `rec`.
- **Three helper functions**, all in `event_agents.py`: `_alert_agent_source_slug(agent, rec)`
  prefers `ALERT_EVENT_DISPATCH[alert_event]['source_slug']` (the ORIGINAL retired detector's own
  slug) over `agent.slug`/`agent.name` directly — without this, the 3 generic post-collapse channel
  agents would each show their own generic name ("Alert channel: Email") when independently
  dispatching the SAME record to their one channel, three different labels for what is really one
  alert. `_tag_token(value)` sanitises to `[A-Za-z0-9_]+` — Telegram's hashtag entity only recognises
  word characters + underscore, so a raw kebab-case slug (`chase-cancel-alert`) would render as the
  real hashtag `#chase` followed by plain, untapped text `-cancel-alert`. `_agent_tag_line(agent,
  rec)` builds `#<action_agent> #<alert_agent>` for Telegram/ntfy (both sanitised via `_tag_token`).
  `_agent_pill_html(agent, rec)` builds the email equivalent as two small inline-`style=` `<span>`
  badges (readable, unsanitised form — email has no hashtag constraint, and most clients strip
  `<style>` blocks/external CSS, so this can't reuse the app's own `.algo-status-pill` class).
- **Where each value comes from.** Both helpers call `resolve_origin(rec['extra'].get('agent_id'),
  rec['extra'].get('agent_name'))` for the action-agent value — the EXACT same SSOT every alert's own
  "Agent:" line already uses, never a second independent resolution.
- **Splice points inside `_send_channel`.** `body` always gets the tag line appended (covers ntfy,
  which reads `body`, and telegram's `tg or f"{title}\n{body}"` fallback for a bare 2-tuple
  renderer). `tg`, when already truthy (a renderer that built one explicitly), also gets it appended.
  Email: the pill row is spliced into the HTML body via `_append_agent_pill_to_html()` (inserted
  before `</body>` when present, else appended) — covers both a renderer's own structured 4-tuple
  payload and `_send_channel`'s own `<pre>`-wrapped fallback synthesis for a bare 2-tuple renderer.
- **Default field value.** `AlgoOrderInfo.agent_origin` (orders-display feature, same day, see the
  entry above) and this alert tag are deliberately two separate mechanisms sharing one resolver
  (`resolve_origin`) — the order display shows the action agent only; this alert tag additionally
  shows which agent dispatched the notification.
- **Golden-test cost, paid in full, not skipped.** ~35 tests across `test_alert_golden.py` (incl. 2
  SHA-pinned email-body hashes), `test_event_agents.py`, `test_alert_agent_dsl_examples.py`, and
  `test_alert_channel_collapse.py` asserted exact rendered text/hashes and were re-derived against
  the real dispatch output (not hand-computed) — every SHA value in these files was produced by
  actually running the real code with the fix applied, confirmed via a throwaway script before
  editing each assertion.
- **Reviewed, no renames needed.** The operator's ask also said "the agent names should be short.
  update the agent names if required" — audited: every seeded agent's `name` field (`event_agents.py`
  `SEEDED_AGENTS`) is already a 2–4-word label ("Error alert", "Agent alert", "Cycle breach", "Market
  summary", etc.), none read as a sentence. No renames were made.
- Invariant: an alert's displayed action-agent and alert-agent values are resolved by the identical
  functions this module's other alert text already uses — never a second, independent lookup. A
  collapsed alert type's 3 generic channel agents always agree on the SAME alert-agent label for one
  record, via `source_slug`, never 3 different ones.

**Alert header layout — two lines on Telegram and ntfy, `Agent:`/`Source:` labels only, email subject
without a doubled timestamp (2026-11-02 one-line trial, reverted 2026-11-03/04; subject de-dup
2026-11-08)** — Describes the code as it is now in [alert_utils.py](backend/shared/helpers/alert_utils.py).
The one-line `Alert: {name} (#{id}) | {IST} | {EST}` form and the `Alert:` label from 2026-11-02 were both
reverted. Do not re-apply them without a fresh operator decision.
- **Telegram and ntfy: two lines.** `dispatch_payload()`
  ([alert_utils.py:997-1008](backend/shared/helpers/alert_utils.py#L997)) puts the identity on line 1: the
  first line of `format_notification_header()` plus `branch_tag`. That line is `Agent: {name} (#{id})`,
  `Agent: manual`, `Agent #{id}`, or `Source: {process}[ triggered manually|by {agent}]`. Line 2 carries the
  `[SIM]`/`[REPLAY]` bracket, the dual-tz timestamp and the warning banner. The tag table follows after a
  blank line. With neither an agent pair nor a process pair, the message falls back to a title line,
  `{prefix}{branch_tag} — {ist}` ([:1005-1008](backend/shared/helpers/alert_utils.py#L1005)).
- **No `Alert:` label anywhere.** `_relabel_agent_label_to_alert()`
  ([alert_utils.py:752](backend/shared/helpers/alert_utils.py#L752)) is a no-op kept as a single place to
  change. Every label is `Agent:` or `Source:`. `format_notification_header()`
  ([alert_utils.py:775-839](backend/shared/helpers/alert_utils.py#L775)) returns `"{header}\n{timestamp}"`,
  which is the same two-line shape `dispatch_payload()` uses.
- **Email subject.** `_email_message()` ([alert_utils.py:482-492](backend/shared/helpers/alert_utils.py#L482))
  builds `{Agent|Source}: {subject_detail}{branch_tag}{ mode_tag}` when an identity is known. It appends
  ` | {ist}` only when `ist_display` is not already inside `subject_detail`. A summary's subject already
  carries the timestamp, so it is not doubled (2026-11-08). The branch and mode tags stay in the subject, so
  PAPER/SIM/REPLAY remains visible there. The body's two header paragraphs use the same `Agent:`/`Source:`
  label.
- **Email table overflow.** Data `<td>` cells wrap:
  `white-space:normal;word-break:break-word;overflow-wrap:break-word`
  ([alert_utils.py:2060-2063](backend/shared/helpers/alert_utils.py#L2060)). `<th>` keeps `nowrap`
  ([:2046](backend/shared/helpers/alert_utils.py#L2046)), because its labels are short and fixed.
- Tests: [test_alert_golden.py](backend/tests/test_alert_golden.py),
  [test_dispatch_payload_title_and_subject.py](backend/tests/test_dispatch_payload_title_and_subject.py),
  [test_rich_alert_custom_message.py](backend/tests/test_rich_alert_custom_message.py),
  [test_alert_header_identity_2026_11_03.py](backend/tests/test_alert_header_identity_2026_11_03.py).
- Invariant: on Telegram and ntfy, identity is line 1 and the timestamp is line 2. The only identity labels
  are `Agent:` and `Source:`. The email subject never carries the timestamp twice.

**Email DSL table cells wrap instead of overflowing; `_html_table()` wrap fix applied to every style
variant (2026-11-18, commit `31a7c505`)** — Email tables could show a background box shorter than
their text. Some mail clients force `table-layout:fixed`, which locks column widths. A `nowrap` cell's
text then spills past its own background, and the background cannot grow under forced fixed layout.
The fix makes the text wrap inside the column. In
[`format_html_table.py`](backend/api/algo/grammar_tokens/format_html_table.py) `_html_table()`:
- `th_style` ([`:45`](backend/api/algo/grammar_tokens/format_html_table.py#L45)), `td_style`
  ([`:51`](backend/api/algo/grammar_tokens/format_html_table.py#L51)) and `td_total_style`
  ([`:61`](backend/api/algo/grammar_tokens/format_html_table.py#L61)) use
  `white-space:normal;word-break:break-word;overflow-wrap:break-word` in place of `nowrap`.
- `td_alt_style` ([`:53`](backend/api/algo/grammar_tokens/format_html_table.py#L53)) derives from
  `td_style` by `str.replace`, so it inherits the fix. `td_total_style` is a separate literal and needed
  its own change.
- This is a different helper from the alert email table in `alert_utils.py` (see "Alert header layout"
  above). There `<th>` stays `nowrap`, because its labels are short and fixed. Here the headers are long
  relative to a narrow column, so `<th>` wraps too.
- Invariant: a table-cell `white-space` wrap fix must be applied to every style literal in the function,
  including a total or alternating row that does not inherit from the base. Otherwise the overflow
  resurfaces only in the unfixed variant's rows.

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

**Alert-agent audit, all 4 waves — every remaining direct-send alert path converted to log+dispatch
(2026-11-03; commits `2a9388e2`, `38cafa51`, `30cb90d9`, `7885223c`)** — Operator instruction: "audit
all the alerts and make sure every one of them is generated by alert agent. The real functionality
should add the messages to log with proper tags so that the alert agent pick them and show in alert
notification. The notification, format, tags, names, message, everything is driven by tags, info
levels, and messages in the logs." This closes the last few paths that still called
`_send_telegram`/`send_ntfy_alert`/`send_email` (or built their own ad-hoc payload) directly instead of
logging through `_DISPATCH_LOGGER` and letting an `event_agents.py` agent render and route it — the
same SSOT pattern the rest of the alert pipeline already follows (see "Every alert leads with its
origin" and "Alert channels resolved by a routing tree" above). No `SEED_VERSION` bump was needed for
any of the three new agents — `seed_action(row)` returns `"insert"` unconditionally for a brand-new
slug; version gating only matters when an EXISTING row's shape changes.
- **Wave 0 — real `"Alert: {name} (#{id})"` header for market summary + 5 `generic_notice` alerts.**
  `send_summary()` ([alert_utils.py](backend/shared/helpers/alert_utils.py)) gained
  `agent_name`/`agent_id` params, threaded into the `_DISPATCH_LOGGER` extra dict;
  `_render_summary()` passes them into `dispatch_payload()`. New
  `event_agents.py:generic_notice_identity_extra(alert_event)` resolves the real agent id/name for the
  5 `generic_notice` alert types (gtt-asymmetric, oco-double-fire, ticker-recovered, ticker-degraded,
  visitor-report, deploy-sync) via `get_agent_id_by_slug()`, so their `background.py` producer call
  sites now carry a real identity instead of rendering with none. This was groundwork — it did not
  convert any NEW direct-send path, it fixed the HEADER on paths already routed through
  `event_agents.py`.
- **Wave 1 — 05:35 IST market-status report.** `_action_live_send_market_status`
  (`actions_live.py`) used to call `_send_telegram`/`send_ntfy_alert` directly. Rewritten to log ONE
  record via `_DISPATCH_LOGGER` with an explicit per-record `channels` list (telegram always, ntfy
  conditionally) and `agent_id` resolved via `get_agent_id_by_slug("market-status-alert")`. New seeded
  agent `MARKET_STATUS_ALERT_AGENT` (slug `market-status-alert`) + `_render_market_status()` — uses
  the per-record `out[4]` channel-override mechanism (`event_agents.py:_dispatch_agent()`,
  `channels = out[4] if len(out) > 4 else agent_channels`), the same generic mechanism `BREACH_AGENT`
  already used, confirmed NOT breach-specific.
- *Superseded 2026-11-12 (commit `0216d534`) — `notify=` is removed entirely, with no replacement.
  `ACTION_NOTIFY_AGENT` is retired (deactivated, never deleted). Tests:
  `test_actions_notify.py::test_notify_action_symbols_removed_from_actions_module`,
  `::test_notify_renderer_removed_from_event_agents_module`,
  `::test_action_notify_agent_retired_from_seeded_agents`. Historical record only.*
- **Wave 2 — the `notify=[...]` action param.** `_al_notify_send_one_channel` (per-channel direct-send
  helper in `actions.py`) deleted entirely. New `_al_notify_channels_for_log()` converts the action's
  `notify=` channel list into the same `[{channel, enabled, ...params}]` shape the per-record override
  expects; `_al_maybe_notify_action` now logs one record via `_DISPATCH_LOGGER` after its existing
  mode-gate/throttle checks, wrapped in try/except so a logging failure never blocks the action itself.
  New seeded agent `ACTION_NOTIFY_AGENT` + `_render_action_notify()` — no separate header needed, since
  the action's own `full_message` already embeds identity.
- **Wave 3 (final) — postback CANCELLED alert.** `_opp_send_cancel_alert()`
  (`orders.py`) used to build its own message and call `send_ntfy_alert` directly. New
  `_opp_cancel_alert_identity(order_id)` resolves the real `agent_id`/`agent_name` from the
  `AlgoOrder`/`Agent` tables by `broker_order_id`; the function now logs ONE record via
  `_DISPATCH_LOGGER.warning(...)` with `alert_event="order_cancelled"`, `action_required=True`
  (forces urgent ntfy + a forced email entry via the existing binary action_required gate — see
  "Alert message format" above), and an explicit ntfy-only `channels` list. New seeded agent
  `ORDER_CANCELLED_AGENT` + `_render_order_cancelled()` — this renderer calls
  `format_notification_header()` UNCONDITIONALLY (defaults to `"Agent: manual"` when no identity is
  resolved), deliberately different from Wave 0/1/2's genuinely agent-less system/infra alerts (which
  build a header only when identity IS present) — an order-scoped alert always has SOME actor (a real
  agent or the manual sentinel), so it must always show a header; a system/infra alert (market status,
  deploy sync) can be genuinely agent-less and must not fabricate "Agent: manual" for it. The
  chase-own-requote early-return path in the same function is unchanged — still a bare `logger.debug`
  with no alert tag, since that's a routine, self-resolving event that must never page the operator
  (see "Alert routing hygiene" above).
- *Superseded 2026-11-12 — the count is now 16 (`test_seeded_event_agents_frontend_fixture.py:84`).
  `ACTION_NOTIFY_AGENT` is retired, so the three-addition list below no longer holds. Historical record only.*
- `SEEDED_AGENTS` grew from 10 (post-2026-10-25 alert-channel collapse) to 13:
  `MARKET_STATUS_ALERT_AGENT`, `ACTION_NOTIFY_AGENT`, `ORDER_CANCELLED_AGENT` are the three additions.
  Frontend fixture `frontend/src/lib/__tests__/fixtures/seededEventAgents.json` and its two guard
  tests (`test_seeded_event_agents_frontend_fixture.py`,
  `agentsEventAgentsRoundTrip.test.js`) were regenerated/bumped to 13 in lockstep, once per wave.
- Tests: `test_alert_header_identity_2026_11_03.py` (Wave 0), `test_market_status_alert.py` +
  `grammar_tokens/test_action_send_market_status.py` (Wave 1), `test_actions_notify.py` (Wave 2),
  `test_alert_routing_hygiene_2026_10_23.py` + `test_order_lifecycle_gaps.py` (Wave 3, extended).
- Deployed to prod same day (commits through `bdbe413d`, which also carries the unrelated Greeks/Risk
  vertical-centering fix, the order-modal left-bar fix, and the `events.py` dead-code removal —
  see the entries elsewhere in this file for those).
- Invariant: every alert in the system is now generated by logging a tagged record and letting
  `event_agents.py` render + route it — there is no remaining path that calls
  `_send_telegram`/`send_ntfy_alert`/`send_email`/`send_telegram_info` directly from outside
  `alert_utils.py`'s own low-level senders and `event_agents.py`'s channel dispatch. A future alert
  path must follow this same log-then-dispatch pattern, never add a new direct-send call site.

**No fabricated "manual" identity; `APP_MESSAGE_AGENT` ends a silent CRITICAL drop; explicit
alert-agent label (2026-11-08, committed)** — Three changes to the identity and dispatch path.
- **Unknown is not manual.** `resolve_source()` branch 2 ([alert_utils.py:745-749](backend/shared/helpers/alert_utils.py#L745))
  returns `("Agent", "unknown", None, None)` when the record carries neither an `agent_id` nor an
  `agent_name` KEY. It used to fall back to `resolve_origin()`'s `"manual"`. The header then reads
  `Agent: unknown` with no action tag. The explicit-manual case is unchanged: a key present with a `None`
  value still means "manual". The two producers that used to hit the fabricated branch now carry a real
  process identity (see "Known gaps" in "Alert identity SSOT"). Tests:
  [test_resolve_source_2026_11_06.py](backend/tests/test_resolve_source_2026_11_06.py).
- **`APP_MESSAGE_AGENT` (`app-message-alert`).** A CRITICAL `AppMessage` matched `ERROR_AGENT`'s catch-all
  condition. `_error_agent_self_alerted()` ([event_agents.py:2031](backend/api/algo/event_agents.py#L2031))
  then skipped it, because it carries `alert_event`. No other seeded agent matched `alert_event="app_message"`,
  so the record reached no channel at all. The fix is a dedicated `generic_notice` agent
  ([event_agents.py:2276-2280](backend/api/algo/event_agents.py#L2276), [:2309](backend/api/algo/event_agents.py#L2309)),
  tag `alert`, min_level WARNING, priority high. `_route_sinks()` ([app_message.py:145-220](backend/shared/helpers/app_message.py#L145))
  now adds the `alert` tag and `self_alerted: True` to every alert-worthy record it logs (error/critical
  level, or a `deploy`/`alert` tag). An ERROR-level app message therefore does not double-fire through
  `ERROR_AGENT` either. Test:
  [test_app_message_critical_delivery.py](backend/tests/test_app_message_critical_delivery.py).
- *Amended 2026-11-12 — `min_level` is now INFO.* `APP_MESSAGE_AGENT` ([event_agents.py:2352](backend/api/algo/event_agents.py#L2352))
  was lowered from WARNING to INFO, because `_route_sinks` deliberately treats a bare `deploy`/`alert`
  tag as alert-worthy at INFO. The gate itself is unchanged. See the 2026-11-12 entry below.
- **Explicit alert-agent label.** `_resolve_tag_labels()` ([event_agents.py:1131](backend/api/algo/event_agents.py#L1131))
  gives the dispatching agent its own slot, and the slot's form now differs by channel.
  - *Telegram and ntfy:* `#via_<slug>`, e.g. `#via_market_status_alert`. `_tag_token()`
    ([event_agents.py:1016](backend/api/algo/event_agents.py#L1016)) lowercases and turns any non-alphanumeric
    run into `_`. The `via_` prefix is applied in `_agent_tag_line()` ([:1198-1202](backend/api/algo/event_agents.py#L1198)).
  - *Email:* a pill labelled `Alert agent: {name}` via `_ALERT_SLOT_PILL_LABEL`
    ([event_agents.py:1213](backend/api/algo/event_agents.py#L1213), [:1235-1240](backend/api/algo/event_agents.py#L1235)).
    The other slots keep their lowercase `action:`/`process:`/`level:` labels.
  - `_dedup_source_labels()` still collapses a duplicate value across all four slots, so `#via_x` is never
    repeated next to an identical action or process token.
- **Deliberately kept, currently unreachable (not a defect).** These seeded agents have no backend producer
  (grep of non-test code finds only the `SEEDED_AGENTS` spec and, where present, the renderer):
  `template_guard` ([event_agents.py:2134](backend/api/algo/event_agents.py#L2134), renderer [:292](backend/api/algo/event_agents.py#L292)),
  `template_attach_fail` ([:2145](backend/api/algo/event_agents.py#L2145), renderer [:363](backend/api/algo/event_agents.py#L363)),
  `partial_gtt` ([:2073](backend/api/algo/event_agents.py#L2073), renderer [:146](backend/api/algo/event_agents.py#L146)),
  `gtt_not_accepted` ([:2330](backend/api/algo/event_agents.py#L2330), renderer [:764](backend/api/algo/event_agents.py#L764)),
  `gtt_orphan_cancelled` ([:2590](backend/api/algo/event_agents.py#L2590)),
  `gtt_asymmetric` and `oco_double_fire` ([:2254-2257](backend/api/algo/event_agents.py#L2254)).
  Their producers went with the Bracket/Template/GTT removal (T3.1–T3.4, 2026-11). They stay seeded and
  renderable. No live code path reaches them. `order_correction` is not in this list: it is live
  ([order_poll.py:213](backend/api/algo/order_poll.py#L213)).
- Invariant: an identity is never fabricated. A record with no identity key renders `unknown`, and only a
  key present with a `None` value renders `manual`. *Amended 2026-11-12:* a CRITICAL `alert_event` record is now consumed by an active agent or falls
  through to ERROR_AGENT, so it no longer depends on a seeded match (see the 2026-11-12 entry). The
  original wording follows: a CRITICAL `alert_event` record always has a seeded
  agent that matches it. The alert-agent label is resolved by `_resolve_tag_labels()` only, never by a
  second lookup.

**Action-layer channel naming removed; alert agents are the only senders (commit `0216d534`, 2026-11)** —
Per the approved plan (`.claude/PLAN.done65.md`), action agents and producer code may only log a tagged
record. A seeded alert agent is the one thing that matches that record, resolves channels through
`alert_routing.py`, and sends. The log record is the sole interface between them.
- **`notify=[...]` removed.** The action-call kwarg is gone with no replacement. `_render_action_notify`
  and the `ACTION_NOTIFY_AGENT` renderer went with it. `_age_validate_action_entries`
  ([routes/agents.py](backend/api/routes/agents.py)) rejects a `notify` key on any `actions` entry. The
  migration `_migrate_agents_strip_notify_from_actions()` ([database.py:1278](backend/api/database.py#L1278))
  strips any stored `notify` key from `actions` and `preamble`, and touches no other field.
- **Two hardcoded `[telegram, ntfy]` literals removed.** `_al_send_agent_close_hold_alert`
  (`actions_live.py`) and `_opp_send_cancel_alert` (`orders.py`) now log only. Per-slug rows in
  `alert_routing.py` carry the channel choice, so the channel is no longer in producer code.
- **Two direct sends converted to log-and-dispatch.** The 08:00 draft-sweep notice in
  `background.py:_ds_tick_draft_sweep` and the error/critical sink `app_message.py:_route_sinks` now
  log a tagged record instead of calling a sender.
- **Deliberately untouched.** The `alert(...)` DSL clause, `Agent.events`, `has_explicit_alert`, and the
  decompiler round-trip are an alert agent's own mechanism for choosing its channels. They are kept intact.
- Invariant: an action or producer never names a delivery channel. Only `alert_routing.py` does, and
  only an alert agent sends.

**Alert pipeline, third round — `order_failure` header, tag and Alerts row agree; CRITICAL
`app_message` gets an identity line; `_error_agent_self_alerted` stops assuming a consumer exists
(2026-11-12, uncommitted)** — Third round in the identity lineage, after "Alert identity SSOT" (2026-11-06) and "No fabricated
'manual' identity…" (2026-11-08, commit `5615564c`). Each item was found by re-auditing those
shipped commits, whose claimed invariants were not fully true. For completeness: `0216d534` removed
action-layer channel naming, and `1a6edeab` fixed a seeded-agent count test. Neither changed identity.
- **`order_failure` identity matches its header.** `order_failure_messages()`
  ([alert_utils.py:1505](backend/shared/helpers/alert_utils.py#L1505)) builds its header from
  `_ORDER_FAILURE_SOURCE_TYPE`/`_ORDER_FAILURE_SOURCE_NAME` ([:1445-1446](backend/shared/helpers/alert_utils.py#L1445)).
  `_send_order_failure_messages()` ([:1567](backend/shared/helpers/alert_utils.py#L1567)) now attaches the
  same pair to the log record's `extra` ([:1616-1617](backend/shared/helpers/alert_utils.py#L1616)). The
  trailing tag and the Alerts tab read the record's `extra`, not the header string, so all three now
  resolve the same `Source: Order failure ...` sentence.
  - *Mode pill.* `mode_tag` is empty for `mode` `live` or unset ([:1466-1468](backend/shared/helpers/alert_utils.py#L1466)),
    so a live rejection shows no pill. The old `[LIVE]` pill is gone.
  - *Subject.* It now reads `{label_word}: Order Rejected {symbol} {side} [{origin}]{branch}{mode} | {ts}`
    ([:1560-1563](backend/shared/helpers/alert_utils.py#L1560)). `label_word` comes from `resolve_source()`
    on the same pair, so the subject cannot say "Agent" while the body says "Source". The old
    `[Manual] RamboQuant Order Rejected:` shape is gone. Golden coverage: `test_alert_golden.py::test_order_failure_golden_text_channels_and_html`.
- **CRITICAL `app_message` has an identity line and a timestamp.** `_route_sinks()`
  ([app_message.py:254](backend/shared/helpers/app_message.py#L254)) sets `source_type="process"` and
  `source_name="App message"` on the record. `_render_deploy_sync` ([event_agents.py:544-571](backend/api/algo/event_agents.py#L544))
  then builds a header, where before it skipped the header entirely. The record still carries
  `self_alerted: True`, so ERROR_AGENT never double-fires on it. Tests:
  `test_app_message_critical_delivery.py::test_critical_app_message_body_carries_source_identity_and_timestamp`.
- **INFO-level `AppMessage` with a `deploy`/`alert` tag reaches a channel.** `APP_MESSAGE_AGENT`'s
  `min_level` is now INFO ([event_agents.py:2352](backend/api/algo/event_agents.py#L2352)). The
  `should_alert` gate ([app_message.py:241](backend/shared/helpers/app_message.py#L241)) is deliberately
  unchanged, and is pinned by `test_app_message.py::test_route_sinks_logs_tagged_record_on_deploy_tag`.
  The gap sat at the consumer, not the gate. No live caller is affected today: the close-summary cron
  logs INFO with unrelated tags. Test: `test_app_message_critical_delivery.py::test_info_level_deploy_tagged_app_message_now_reaches_a_channel`.
- **`_render_deploy_sync` `trigger_known` uses key presence.** It was hardcoded to
  `not has_process_identity`, which is always False for its real producers. It is now
  `_order_scope_trigger_known(x)` ([event_agents.py:567-570](backend/api/algo/event_agents.py#L567)),
  the same rule `_render_market_status` uses. Latent today: no `generic_notice` producer sets
  `agent_id` or `agent_name`.
- **`_error_agent_self_alerted` no longer assumes a consumer exists.** Its signature is now
  `(agent, rec, all_agents=None)` ([event_agents.py:2031](backend/api/algo/event_agents.py#L2031)).
  `dispatch()` ([:1738](backend/api/algo/event_agents.py#L1738)) passes its agent list into
  `_dispatch_agent()`, and the call at [:1540](backend/api/algo/event_agents.py#L1540) forwards it.
  For a CRITICAL record carrying `alert_event`, ERROR_AGENT is skipped only when some OTHER active
  agent's own `conditions` match the record. The check uses the same `evaluate()` path as
  `_record_matches_any_agent()` ([:1830](backend/api/algo/event_agents.py#L1830)).
  - ERROR_AGENT and `UNROUTED_ALERT_AGENT` are excluded from that check, so neither covers for the other.
  - "Other" means active only. `load_agents()` ([:1930](backend/api/algo/event_agents.py#L1930)) returns
    `Agent.status == "active"` event agents.
  - If no other agent matches, the record falls through to ERROR_AGENT and is delivered there. It is
    not dropped. Live case: `concurrent_chase_refused` ([chase.py:3413](backend/api/algo/chase.py#L3413))
    has no dedicated consumer. The sibling `send_order_failure_alert(..., bypass_gates=True)` call in
    `chase.py` is left in place.
  - `all_agents=None` keeps the old unconditional skip for direct callers. An explicit
    `self_alerted=True` still short-circuits before any of this.
  - Matching is on conditions, not delivery. A matched agent whose channels are gated by
    `_log_only` or the action-required gate still counts as routed, as before.
  - *Test gap.* No test pins the new no-consumer fall-through by name. `test_alert_routing_hygiene_2026_10_23.py:440`
    covers the CRITICAL+`alert_event` skip itself. A dedicated test is outstanding.
- **Cleanups, no behaviour change beyond the lines named.**
  - `_render_error` ([event_agents.py:813-864](backend/api/algo/event_agents.py#L813)) calls
    `format_notification_header()` once and uses its full output. The stray blank line is gone.
  - `_render_order_correction` ([:389-438](backend/api/algo/event_agents.py#L389)) drops its trailing
    `(source=...)` suffix, because the header already names the corrector.
  - `_alert_agent_source_slug` ([:993](backend/api/algo/event_agents.py#L993)) is intentionally not
    uniform. A collapsed event uses its retired detector's `source_slug` from `ALERT_EVENT_DISPATCH`.
    A dedicated agent falls back to `agent.name` (2026-11-06 fix). This is not a defect, and it is pinned by a test.
  - `_send_email_to_recipients` is deleted. Nothing in `alert_utils.py` references it.
  - `_relabel_agent_label_to_alert()` ([alert_utils.py:739](backend/shared/helpers/alert_utils.py#L739))
    stays. It has live callers at [:514](backend/shared/helpers/alert_utils.py#L514),
    [:517](backend/shared/helpers/alert_utils.py#L517) and [:984](backend/shared/helpers/alert_utils.py#L984).
- **Notify-strip migration covers `preamble`.** `_migrate_agents_strip_notify_from_actions()`
  ([database.py:1278](backend/api/database.py#L1278)) strips the `notify` key from both `actions` and
  `preamble` entries. A new `_age_validate_preamble_entries()` ([routes/agents.py:1301](backend/api/routes/agents.py#L1301))
  runs on create and PATCH ([:1510](backend/api/routes/agents.py#L1510), [:1665](backend/api/routes/agents.py#L1665)).
  It is narrower than `_age_validate_action_entries`, because a preamble `alert(...)` entry has no
  `params` key. Tests: `test_migrate_agents_strip_notify.py::test_migrate_agents_strip_notify_also_covers_preamble_shape`,
  `test_actions_notify.py::test_age_validate_preamble_entries_rejects_notify_key`. Live `preamble` rows
  were not re-verified in this round, so the migration closes the gap going forward only.
- Invariant: every alert identity is resolved from the record's `extra` through `resolve_source()`, so a
  header, its trailing tag and its Alerts row cannot disagree. A CRITICAL `alert_event` record is either
  consumed by an active agent or falls through to ERROR_AGENT. It is never dropped on the assumption
  that a consumer exists.

**Temporary delivery trace on `_send_channel()` — audit-only, remove once answered (2026-11-18, commit
`ff424d33`)** — A live audit found 2 genuine CRITICAL conn-service records that structurally matched
`ERROR_AGENT` but could not be confirmed delivered or dropped. `kind='event'` agents never write an
`AgentEvent` row, so nothing in the DB recorded either outcome. `_send_channel()`
([`event_agents.py:1277`](backend/api/algo/event_agents.py#L1277)) now emits an INFO trace on channel
success and a WARNING on failure (lines [:1294](backend/api/algo/event_agents.py#L1294),
[:1431](backend/api/algo/event_agents.py#L1431), [:1443](backend/api/algo/event_agents.py#L1443)).
Both go through `_EVENTS_LOGGER`, not the skip-listed module logger. The commit confirms the records
are not alert-shaped, so they cannot recursively match `ERROR_AGENT` or `UNROUTED_ALERT_AGENT`. The
code marks this block TEMPORARY ([:1283](backend/api/algo/event_agents.py#L1283),
[:1398-1425](backend/api/algo/event_agents.py#L1398)). It is diagnostic only. Remove the trace once
the audit question is answered. Invariant: a delivery trace is never alert-shaped, or it feeds back
into the alert pipeline.

**Alert identity SSOT — `resolve_source()` separates "who triggered it" from "which process produced
it"; background processes stop borrowing a fake agent; trailing tag becomes four slots (2026-11-06
IST; commits `631777aa` foundation, `a65b0a66` 8 background producers, `17e55448` order-scoped
renderers, `7d5e0d95` GTT mechanical fix, `466b0aa7` CC-gate refactor, `0cbf300d` log level; docs
archive `02c6571c`.)** — Operator: "there are two layers here. The source that
generated the log... the alert agent then processes it", and "this is ssot. the alert agent framework
should use this". Before this change, every alert header and trailing tag was built from a two-state
model: a real agent, or the literal `"manual"`. Anything without an agent was mislabelled
`Agent: manual`. That covered background jobs (ticker watchdog, deploy sync, market status, visitor
report), bare ERROR+ log lines, and the order-scoped processes (chase, template attach, GTT wing,
order poll) that act on a real order's behalf. Background producers had been borrowing a seeded
`Agent` row's identity through `get_agent_id_by_slug()` purely to fill that model. Often the row was
retired. Three independent identity roles now exist. Each has exactly one resolving function:
- **Action / trigger agent** — who caused the event (a real agent, or `"manual"`). Resolved by
  `resolve_origin()` ([alert_utils.py:613](backend/shared/helpers/alert_utils.py#L613)). Unchanged.
- **Process** — the background job or subsystem that produced the log line. Resolved by
  `resolve_source()` ([alert_utils.py:670](backend/shared/helpers/alert_utils.py#L670)) from the
  record's own `source_type` / `source_name` keys.
- **Alert agent / dispatcher** — the agent whose channel rules sent this message. Still
  `_alert_agent_source_slug()` in [event_agents.py](backend/api/algo/event_agents.py), unchanged.

**`resolve_source(extra)` — the SSOT.** It returns `(label_word, label_sentence, process_tag,
action_tag)`. It has two branches.
- **Branch 1, `source_type in ("process", "error")` with a truthy `source_name`.** This is a process.
  The action tag is resolved only when the caller actually set an `agent_id` or `agent_name` KEY
  (checked with `in extra`, not by truthiness). A caller that sets neither key gets `action_tag=None`
  and a trigger-free sentence. The label is `"Source"`. The sentence is one of:
  - `"{process}"` for a pure process with no known trigger.
  - `"{process} triggered manually"` when the resolved action is `"manual"`.
  - `"{process} triggered by {agent}"` when a real agent is known.
  - `"... (error)"` appended for `source_type == "error"` only. This marks a bare logger-derived
    name in the HEADER. The trailing tag keeps the plain process name.

  The trigger is folded into ONE sentence. It is never a second line.
- **Branch 2, everything else.** Amended 2026-11-08: a record with neither identity KEY renders
  `unknown`, never `manual`. See the no-fabricated-manual entry above. Otherwise the behaviour is unchanged. The label is `"Agent"`, the
  sentence is `resolve_origin(agent_id, agent_name)`, and there is no process tag.

**Header composition.** `format_notification_header()`
([alert_utils.py:753](backend/shared/helpers/alert_utils.py#L753)) delegates the label decision to
`resolve_source()` and only renders what it returns. It takes two new kwargs. `source_type` and
`source_name` select the process branch. `trigger_known` (default `True`) is the escape hatch for the
"no trigger at all" case. A bare `agent_id=None` is ambiguous. It means "manual" for an order-scoped
alert, but "no trigger" for a background job with no cause. Callers that know which case they are in
say so explicitly. `_source_extra()` ([alert_utils.py:646](backend/shared/helpers/alert_utils.py#L646))
builds the `extra`-shaped dict from those scalars. The resulting label forms are:
- `Source: Ticker watchdog` for a pure process.
- `Source: chase triggered manually` or `Source: chase triggered by {agent}` for a process acting for a
  known trigger.
- `Agent: {name}` / `Agent: manual` / `Agent #{id}`, unchanged, for a direct agent or manual action
  with no process layer.

`dispatch_payload()` ([alert_utils.py:855](backend/shared/helpers/alert_utils.py#L855)) resolves its
identity through `_dp_resolve_identity()` ([alert_utils.py:820](backend/shared/helpers/alert_utils.py#L820)).
That helper was extracted in `466b0aa7` purely to keep `dispatch_payload`'s own cyclomatic complexity
under the radon D-grade gate. It is a pure refactor with no behaviour change. In `dispatch_payload`,
"trigger known" is plain value truthiness. A rich alert or a summary has no "manual, agent-less"
concept.

**Order-scoped renderers adopt the Source sentence (`17e55448`).** Six renderers now show
`Source: {process} triggered manually/by {agent}` instead of only `Agent: {origin}`. They are
`_render_chase_cancel`, `_render_partial_gtt`, `_render_template_attach`, `_render_order_correction`,
`_render_gtt_not_accepted` and `_render_order_cancelled` (the renderer behind `ORDER_CANCELLED_AGENT`,
[event_agents.py:596](backend/api/algo/event_agents.py#L596); the agent row is at
[:2308](backend/api/algo/event_agents.py#L2308)). The order's real `agent_id` / `agent_name`
resolution is unchanged. It is re-purposed as the trigger half of the sentence. Each passes
`trigger_known=_order_scope_trigger_known(x)` ([event_agents.py, ~L884-899](backend/api/algo/event_agents.py#L884)).
That helper mirrors the same key-presence check `resolve_source()` applies to the raw record, so the
header and the trailing tag can never disagree about whether a trigger exists. `_render_order_correction`'s
process name is dynamic. It is `source.replace("-", " ")` at [order_poll.py:247](backend/api/algo/order_poll.py#L247),
because four background correctors (order-poll sweep, open-order watchdog, postback follow-up, chase
backstop) fire through this one renderer.

**ERROR_AGENT catch-all derives its process from the logger (`_render_error`).**
`_render_error()` ([event_agents.py:674](backend/api/algo/event_agents.py#L674)) is not order-scoped.
Its source name is now the record's logger name, via `_error_catch_all_extra()`
([event_agents.py:902](backend/api/algo/event_agents.py#L902)). The same helper feeds the trailing tag,
so the header's process name and the `#<process>` tag cannot disagree. Two things were dropped as
redundant. One is the generic "RamboQuant error" filler line. The other is the full-logger-name body
line, which the header already shows. The log message is now the body's only content, per the
operator: "the process's own log message is the central message of the alert". An error record is
never claimed to be "manual" unless it actually carries a real `agent_id` or `agent_name`.

**Background producers stop borrowing a fake agent.** The producers below previously called
`get_agent_id_by_slug()` to borrow a seeded `Agent` row's identity. They now log a literal
`source_type="process"` plus a real `source_name` at the call site. `generic_notice_identity_extra()`
and `_GENERIC_NOTICE_IDENTITY` in [event_agents.py](backend/api/algo/event_agents.py) were deleted.
The producers that remain (verified by grep 2026-11-08) are:
- Ticker recovered / degraded: [background.py:6377](backend/api/background.py#L6377), [:6489](backend/api/background.py#L6489).
- Visitor report: [background.py:6788](backend/api/background.py#L6788).
- Deploy sync: [background.py:8563](backend/api/background.py#L8563).
- Market summary (scheduled close cron): [background.py:8725-8730](backend/api/background.py#L8725),
  which calls `send_summary()` ([alert_utils.py:1212](backend/shared/helpers/alert_utils.py#L1212)).
- Market status report: [action_send_market_status.py:237](backend/api/algo/grammar_tokens/action_send_market_status.py#L237).

The GTT reconciler and OCO watcher producers that earlier revisions listed no longer exist in the
codebase. Their `gtt_asymmetric`/`oco_double_fire` agents are covered in "Alert header layout" and the
no-fabricated-manual entry below.

The producers never pass a trigger key. They omit `agent_id` and `agent_name` from their `extra` dict
entirely. The renderer decides `trigger_known` by key presence (`_order_scope_trigger_known()`,
[event_agents.py:1028](backend/api/algo/event_agents.py#L1028)). So a producer that omits both keys renders
the process name with no "triggered" phrase and no action tag, for example `Source: Ticker watchdog`.
`_render_market_status()` ([event_agents.py:674-677](backend/api/algo/event_agents.py#L674)) used
`trigger_known = not has_process_identity` until 2026-11-08. That was always False for its producer, and it
dropped a real agent trigger. It now uses the key-presence check too. A producer that omits the keys never renders
"triggered manually". The `trigger_known` decision lives in the renderer, not in the producer.
User registration ([routes/auth.py:289](backend/api/routes/auth.py#L289)) gained a real identity for
the first time. Previously it had none at all.

**GTT unverified-tracked log carries `agent_id` (`7d5e0d95`).** The `gtt_unverified_tracked` record
at [template_attach.py:2129](backend/api/algo/template_attach.py#L2129) now carries `agent_id`, the
same way its sibling block does. Without it, a GTT that was placed but not yet verified showed no
action identity. Test:
`test_template_attach_gtt_unverified_not_discarded.py::test_gtt_unverified_tracked_log_carries_agent_id`.
This is a mechanical fix. It does not change the identity model. (This test, and the
`gtt_unverified_tracked` log record it covered, no longer exist — `template_attach.py` was removed
in the later Bracket/Template/GTT removal, T3.1, 2026-11. The identity-model fix described above is
otherwise unaffected; only this one producer and its test are gone.)

**Trailing tag — four independent slots, dedup across all four (`_agent_tag_line` /
`_agent_pill_html`).** The trailing tag line is now built from four slots, in this order:
action/manual, process, alert-agent, log-level. Each slot is an independent value.
- `_resolve_tag_labels()` ([event_agents.py:987](backend/api/algo/event_agents.py#L987)) is the one
  place that builds the four labels. Telegram/ntfy (`_agent_tag_line`,
  [event_agents.py:1026](backend/api/algo/event_agents.py#L1026)) and email (`_agent_pill_html`,
  [event_agents.py:1046](backend/api/algo/event_agents.py#L1046)) both read from it, so the two channels
  cannot diverge. Email renders the same four values as readable badges. Telegram renders them as
  underscored hashtags.
- The action and process slots come from `resolve_source()`, never from a second resolution.
- A slot that does not apply is omitted, never blanked or placeholder'd.
- The log-level slot is `_level_tag_for()` ([event_agents.py:948](backend/api/algo/event_agents.py#L948)).
  It reads `rec["level"]` directly, because a hand-built test record may not keep the positional
  `tags[0]` convention.
- `_dedup_source_labels()` ([event_agents.py:966](backend/api/algo/event_agents.py#L966)) generalises
  the old two-slot dedup to all four. It compares by tag token, so "Manual" and "manual" collapse.
  Tag order is preserved among the survivors.
- By-id special case, preserved. When the record's own `agent_id` equals the dispatching agent's id,
  the action slot is dropped outright. The alert-agent tag is the more specific and stable identifier.
- The ERROR_AGENT catch-all uses `_tag_source_extra()`
  ([event_agents.py:925](backend/api/algo/event_agents.py#L925)). It gates on the render key, never on a
  level or content heuristic. A real ERROR-level record that carries its own `agent_id` therefore
  keeps its own identity.
- Live fix, 2026-11-05 (operator: "same tag is repeating multiple places. show only unique tags in
  alerts"). Action and alert tokens could resolve to the same value, for example both `manual`.
  Dedup prevents `#x #x`. The second copy is dropped, not the first.

**Log-level tag from the real tier (`0cbf300d`).** `_v2_send_rich_alert()`
([agent_engine.py:1896](backend/api/algo/agent_engine.py#L1896)) logs through `logger.log(_level, ...)`,
not a hardcoded `logger.info`. The level comes from the firing agent's tier:
`critical`→CRITICAL, `high`→ERROR, `medium`→WARNING, `low`/`info`→INFO
([agent_engine.py:1887-1894](backend/api/algo/agent_engine.py#L1887)). It never maps to DEBUG, because
`LogStoreHandler`'s floor is INFO and a DEBUG record would silently never dispatch. The record also
carries `self_alerted=True`. Without it, `tags_for()` auto-tags a CRITICAL record `"error"`, and
`ERROR_AGENT` would double-alert on every high- and critical-tier rich alert. The same
`self_alerted` convention is used by chase's exhaustion path and `actions_live.py`'s close failure path
(`_error_agent_self_alerted`).

**What this supersedes (read these older entries with the following in mind, do not act on them as
written).**
- "Alert-agent audit, all 4 waves", Wave 0: `generic_notice_identity_extra()` /
  `_GENERIC_NOTICE_IDENTITY` and the `get_agent_id_by_slug()` identity lookup it fed. Both are deleted.
  The background producers now log a literal `source_type` + `source_name`, not a borrowed agent.
- "Every alert leads with its origin", the "Known imprecision" bullet: `_render_error()` reading
  `Agent: manual` for a generic ERROR+ line. It now reads `Source: {logger name} (error)`.
- "Every alert carries a trailing action-agent + alert-agent tag" (2026-10-31): the two-slot
  `#<action> #<alert>` tag line is replaced by the four-slot line above. Its `_agent_tag_line` and
  `_agent_pill_html` are kept as names but rebuilt on `_resolve_tag_labels`.
- "Every alert leads with its origin" (line 1 invariant): still true for `Agent:` renderers. An
  order-scoped or process-scoped alert now leads with `Source: ... triggered ...` instead, so line 1
  is no longer always `Agent: ...`.

**Known gaps and their status (updated 2026-11-08):**
- **Fixed — `routes/lab.py` `_mcp_ping`** ([lab.py:1119](backend/api/routes/lab.py#L1119)). It no longer
  calls `format_notification_header(None, None)`. The producer sets `source_type="process"`,
  `source_name="MCP"`, and `_render_mcp_ping()` ([event_agents.py:440](backend/api/algo/event_agents.py#L440))
  builds the header. The earlier "needs an operator decision" note is resolved: an MCP tool call is a
  process event, not a named agent.
- **Fixed — `_emit_unrouted_self_alert()`** ([event_agents.py:1847](backend/api/algo/event_agents.py#L1847)).
  It now carries `source_type="process"` with `source_name="Alert dispatch scan"`, which is distinct from
  the dispatching `UNROUTED_ALERT_AGENT`'s own name. Before this it fell through to a fabricated "manual".
- **Residual — `_mcp_ping` parameter name.** The producer's parameter is still called `tg_html`, a leftover
  from before the 2026-10 plain-text reversal. Its call sites in `routes/lab.py` pass plain text with no
  markup, and the renderer ships it without `_html_to_plain`. This is a naming-only residual, not a
  rendering defect.
- **Order failure now shows the process form.** `_render_order_failure`
  ([event_agents.py:239](backend/api/algo/event_agents.py#L239)) gets its header from `order_failure_messages()`
  ([alert_utils.py:1498-1499](backend/shared/helpers/alert_utils.py#L1498)). That producer sets
  `source_type="process"`, `source_name="Order failure"` and passes `agent_name` through when the caller
  has it. The result is `Source: Order failure triggered manually|by {agent}`. The earlier note that it
  still said `Agent: ...` is superseded.
- **Dead renderers are kept on purpose.** See the "Deliberately kept, currently unreachable" bullet in the
  no-fabricated-manual entry above. They are not a rollout gap.

Invariant: every alert identity line and every trailing tag is resolved by `resolve_source()` and
`resolve_origin()`. No renderer or producer may compose a second, independent identity. A background
process is never shown as `Agent: manual`, and never as a fabricated trigger. A "triggered manually"
or "triggered by" phrase appears only when a real trigger key is present on the record. The header and
the trailing tag always agree, because both read the same `extra` dict through the same function.

**MCX spot resolution — a transient 4a quote failure never swaps the contract (2026-10-25; commit `21f74618`)** — `_resolve_commodity_spot()` ([`options_helpers.py:191`](backend/api/routes/options_helpers.py#L191)) resolves the MCX future in priority order: the option_symbol contract (`lookup_future_for_option`, [:209](backend/api/routes/options_helpers.py#L209)), then `expiry_hint` ([:213](backend/api/routes/options_helpers.py#L213)), then the front-month ([:215](backend/api/routes/options_helpers.py#L215)). When the option_symbol contract resolved but its 4a price quote failed transiently (broker or thread-pool timeout), step 4b used to rebuild the spot from `expiry_hint` and quote a DIFFERENT contract. Reproduced under forced 4a timeout: the anchor flipped from the option_symbol month to the expiry_hint month. The guard at [:240](backend/api/routes/options_helpers.py#L240) now skips 4b whenever `resolved_via_option_symbol` is set. A 4a failure then returns `(None, "none", …)`, and the caller falls through to its last-resort spot source. Invariant: a transient quote failure changes the price's availability, never which contract anchors it.

**F&O order qty convention** — API now accepts LOTS as input for instruments with 

**Alert evaluation and latching** (2026-09, fixes 11 confirmed loss/rate-of-change condition bugs) —
Agent condition evaluation enforces three critical invariants via the alert engine 
([`backend/api/algo/agent_engine.py`](backend/api/algo/agent_engine.py)):

  **Missing-vs-zero convention (fix #3):** Broker adapters and grammar resolvers must return
  `None` (not a coerced `0`) when a funds/margin field is genuinely absent or unmapped — only
  a broker-confirmed real `0` should trigger a threshold. Applied to RAW broker columns only
  (`cash`, `sod_cash`, `avail_margin`, `used_margin`, `collateral` via `_num_or_none()` in
  [`grammar.py:76–86`](backend/api/algo/grammar.py#L76-L86)); does NOT apply to computed aggregates
  (`pnl`, `day_val`, `day_pct`, etc.) which are `.fillna(0)` by the background summary builder.
  Dhan/Groww adapters use `_dhan_num_or_none()` ([`dhan.py:1591–1601`](backend/brokers/adapters/dhan.py#L1591-L1601))
  and `_gf_or_none()` ([`groww.py:1475–1490`](backend/brokers/adapters/groww.py#L1475-L1490))
  respectively — these check `is not None` (not truthiness), so a real `0` on the first
  present key passes through. Kite tolerates `None`-safe lookups from `.get()` natively.

  **Missing-vs-zero convention extended to display routes (2026-09-29, commit bc7526f9,
  amends existing entry)** — The convention has been extended from adapter + grammar layers
  to the display route layer (`backend/api/routes/funds.py`). `FundsRow` schema fields
  `cash`, `avail_margin`, `used_margin`, `collateral`, `live_cash`, `option_premium` are now
  `float | None` (not blanket float). Backend `_fetch()` applies targeted fillna, excluding
  funds-meaning columns from blanket zero-fill (see line 172: `[c for c in numeric_cols if c
  not in _COL_MAP]`). `_append_total_row` aggregation uses Polars `.sum()` which skips nulls,
  so a TOTAL row is null for a column only when EVERY account is null (never synthesizes
  false "confirmed zero"). Frontend `fundsAggregate.js` helpers (`sumMarginAvail`,
  `sumMarginTotal`, `sumLiveCashTotal`) return `null` only when `fundRows` is null/empty
  (never polled yet); per-field nulls coerce to 0 via `Number(x || 0)` for individual
  account sums. Invariant: a missing broker field survives the API response and is
  preserved in `FundsRow`; frontend null-guard (`fmtMoney` line 579) renders `null → '—'`.
  
  **Per-leaf latch model with hysteresis and escalation (fixes #8/#9):** `_V2_LATCH` (keyed by
  `(agent_slug, metric, scope, account)`) tracks one independent latch per LEAF per ACCOUNT.
  Recovery clears latches only when a value recovers past the re-arm band: re-arm threshold = 
  `thr − worse_dir × 0.2 × |thr|` (fix #9, hysteresis via `_v2_recovered_past_band()` at
  [`agent_engine.py:86–105`](backend/api/algo/agent_engine.py#L86-L105)). Escalation re-fires
  at linear multiples: after cooldown elapsed, an ordered-op leaf re-fires when value moves
  ≥|threshold| further in the worse direction (`_v2_leaf_should_fire()` at
  [`agent_engine.py:108–151`](backend/api/algo/agent_engine.py#L108-L151)); zero-threshold
  leaves (e.g. `cash < 0`) re-fire on cooldown alone. Recovery runs EVERY tick
  (`_v2_apply_recovery()`) regardless of whether matches exist, and MUST run before escalation
  gating. Never treat an absent key (fetch timeout/failure/empty frame) as recovered (fix #5).
  
  **Deploy-survival hydration (fixes #7/#8/#9):** Without persistence, every process restart
  re-fires every standing breach. Fix: `_v2_hydrate_latch()` (async, called once per process
  at [`agent_engine.py:2170`](backend/api/algo/agent_engine.py#L2170) inside `run_cycle()`)
  seeds `_V2_LATCH` from today's `agent_events` rows (both `triggered` and `triggered_suppressed`
  event types — fix #7 makes suppressed fires also record a latch). Helper `_hydrate_latch_from_rows()`
  at [`agent_engine.py:206–230`](backend/api/algo/agent_engine.py#L206-L230) reuses the EXISTING
  `agent_events` table schema (detail JSON already carries metric/scope/account/value), no
  migration required. Hydration reads only today's IST-dated rows; `_V2_LATCH_HYDRATED` flag
  guards against retry-on-failure; daily reset via `_maybe_reset_v2_state()` wipes the latch
  at trading-day rollover.
  
  **Cash and start-of-day cash tokens (fix #4):** The `cash` metric now reads live available
  cash from `'avail cash'` column (mapped to `live_cash` via [`routes/funds.py:31`](backend/api/routes/funds.py#L31)),
  not start-of-day balance. A new `sod_cash` token (returns `'avail opening_balance'`) preserves
  the old start-of-day reading for agents that specifically need the intraday-stable baseline.
  The token name `cash` was kept unchanged so existing agents (e.g. prod's `loss-funds-negative`)
  get the corrected live-cash semantics without requiring re-save.

  **Kind classification for cash/avail_margin metrics must consider the leaf's operator (2026-09-28, commit 36aba654)** — Schedule-only sentinel conditions (`market-open-nse` uses `avail_margin >= -999999999` purely to gate its `fire_at_time` schedule; its former sibling `market-preclose-mcx` did the same until it was retired 2026-10-28 in favour of `market-preclose-mcx-v2`, which is condition-based on `minutes_until_mcx_close` and carries no sentinel) were being mislabeled as real threshold breaches by the alert display layer. Root cause: `_v2_derive_kind()` in [`backend/api/algo/agent_engine.py`](backend/api/algo/agent_engine.py) classified based on metric name alone (`avail_margin`, `cash`), ignoring the operator. Fixed: (1) `_v2_derive_kind(metric, op)` now takes the operator; only `<`/`<=` operators classify as `negative_cash`/`negative_margin` floor breaches. (2) `_v2_format_threshold()` belt-and-suspenders guard: thresholds with `abs() >= 1e8` render as `"n/a"` instead, defending against future similar sentinels. (3) `_v2_send_rich_alert()` renders scheduled info-tier agents (`fire_at_time` set, `tier` in `['info', 'low']`) as `"{agent.name} — Scheduled — {fire_at_time} IST"` in Telegram/email, replacing the kind/threshold table to clarify the alert's purpose. `loss-funds-negative` (tier=critical, uses `op: "<"`) and genuinely alert-firing agents unaffected — verified via golden byte-for-byte render tests. Invariant: alert kind classification must never treat a schedule-only sentinel as a real threshold breach.

**Market daily window** — 08:00–23:31 IST. Ticker stops at 23:31; closed window 23:31→08:00 IST —
routes serve the `daily_book` snapshot only. Settlement snapshots: NON-MCX at 15:45 and MCX at 23:45
(close+15 min) write `ltp` and never touch `prev_close`. The 08:00 job
`fix_daily_book_prev_close()` ([`daily_snapshot.py:1166`](backend/api/algo/daily_snapshot.py#L1166),
scheduled from `_ds_tick_prev_close_fix` at [`background.py:3463`](backend/api/background.py#L3463))
is **no longer the mechanism that sets `prev_close` in normal operation**. Its settlement-map UPDATE
([`daily_snapshot.py:1239-1250`](backend/api/algo/daily_snapshot.py#L1239)) targets
`WHERE d.date = today` (the new session's date), and no rows dated that day exist before 08:00:
snapshots written 00:00–07:59 are attributed to the prior session by `session_date_of()`
([`expiry_freeze.py:180`](backend/api/algo/expiry_freeze.py#L180)). In normal operation the UPDATE
matches zero rows. The job still runs and records `task_markers.prev_close_fix_date` via
`_pcf_mark_done()`. Its live effect is the catch-up path: `_sg_recover_close_reset()`
([`background.py:3177`](backend/api/background.py#L3177)) and the loop tick both consult that same
marker through `_pcf_marker_date()` ([`background.py:3133`](backend/api/background.py#L3133)), so a
second run on the same IST day is blocked. **Late-catch-up stomp guard (fixed, commit `8b4f516e`):**
the marker alone only prevented a *duplicate* run — it did not stop a *missed* 08:00 run from catching
up *after* that same day's own EOD write (15:45/23:45), which would have overwritten the EOD row's
already-correct `ltp` with the stale morning settlement `close_price`. Fixed via
`_pcf_eod_already_fired_today(today)`, consulted by both call sites before running
`fix_daily_book_prev_close`: checks `_snapshot_fired_today` first, then falls back to a direct DB
existence check against the UPDATE's own target set (`date=today AND kind IN ('holdings','positions')`)
— the fallback closes a second gap found while fixing the first: `_preload_snapshot_sentinels()` only
seeds from `kind='positions'` rows, so a holdings-only day would have left the sentinel unseeded and
the stomp would still have gone through. Degrades to "proceed" (not a hard failure) on any DB error.
In steady-state operation this job is now a no-op every single trading day — `_build_settlement_map()`
still makes a real broker round-trip for a job that then matches zero rows; removing the job entirely
is an operator decision, not made here. Full schedule: memory `project_market_daily_window`.

**`close_settled` double-fire on midnight rollover (2026-10-20, commits `5295f432`, `4b2b4f17`,
`2220074d`)** — Root cause: `MarketLifecycle.poll()`
([`market_lifecycle.py`](backend/api/algo/market_lifecycle.py)) reset `_settled_fired` for every
exchange on a bare calendar-date rollover. `_last_close_at` is not cleared across midnight, so for an
exchange already closed and settled, `now >= last_close + settled_offset` was true the instant the
flag cleared. `close_settled` fired a second time after midnight, and `snapshot_daily_book(settled=True)`
wrote a second row dated the next calendar day. That row's `prev_close` came from a broker
`close_price` that had not yet settled, so it equalled `ltp`.
Fix, four parts: (1) The rollover reset is deleted (comment block at
[`market_lifecycle.py:158-173`](backend/api/algo/market_lifecycle.py#L158)); `_last_seen_date` is gone,
guarded by `test_no_dead_last_seen_date_field`. The only re-arm points are the open transition
([`:203`](backend/api/algo/market_lifecycle.py#L203)) and, added in `2220074d`, the close transition
([`:229`](backend/api/algo/market_lifecycle.py#L229)), which clears a flag hydrated from the prior
close cycle. (2) `_hydrate_from_audit()` ([`:315`](backend/api/algo/market_lifecycle.py#L315))
restores `_last_close_at` and `_settled_fired` from `MarketLifecycleEvent` rows (26h lookback) once
per process. An already-elapsed settle window is marked handled and never fired late. (3)
`snapshot_daily_book(target_date=None)` defaults to `session_date_of(now_ist)`
([`daily_snapshot.py:1403-1416`](backend/api/algo/daily_snapshot.py#L1403)), not `now_ist.date()`.
Explicit `target_date` callers are untouched. (4) `_session_guard()` uses the same session date for
the EOD sentinel checks only ([`background.py:3377-3378`](backend/api/background.py#L3377)).

**Downstream regression this fix exposed, also fixed (commit `047aaf9e`):**
`positions.py:_positions_snapshot`'s closed-hours qty=0 keep-filter
(`db.qty != 0 OR db.date = :today_ist`) used bare `now.date()` for `:today_ist`. Before the
`close_settled` fix above, the double-fire bug's spurious midnight-dated batch happened to match
that bare date, which is what kept a flat (`qty=0`) closed-out position visible in the closed-hours
grid overnight — removing the double-fire removed that accidental support, and flat positions
started silently disappearing from the grid during 00:00–08:00 IST (and across weekends/holidays),
violating the "never blank during closed hours" invariant above. Fixed by walking `:today_ist` back
(bounded, 10 iterations, via `fetch_holidays("NSE")` + `is_trading_day()`, no live probe) to the most
recent real NSE trading day, and changing the comparison to `db.date >= :today_ist` — `>=` is
load-bearing on its own: an MCX evening-session EOD batch can legitimately be dated ON an NSE
holiday, which `=` would wrongly exclude after the floor-walk steps past it. `holdings.py`'s
equivalent reader has no analogous qty/date filter at all — confirmed unaffected, no parallel fix
needed. One Sunday-specific case changed behavior as a side effect (a flat position previously
hidden by an unrelated `snapshot_cutoff` boundary quirk is now correctly shown) — a second instance
of the same invariant being restored, not a new regression.

**Deploy coupling — these commits are not independently shippable.** Cherry-picking a subset
reproduces a version of the regression this section describes: `5295f432` requires `a3a88aac` AND
`047aaf9e`; `4b2b4f17` requires `2220074d`; `2a549a3d` requires `8b4f516e`; `0b203d07` requires
`fdfa37a5`. Ship the full range together.

**Empirical note — corruption is narrower than first reported.** The first analysis concluded the
corruption happened "every single night". That came from a flawed check: filtering by `captured_at`
time only catches weekend-frozen artifacts, because a weekday double-fire row is overwritten by that
day's legitimate evening write a few hours later. The corrected method compares each `ltp` with the
next weekday's `prev_close` (prod, 2026-09-01 → 2026-10-19): **88.7% agreement (2731 of 3079
pairs)**. All disagreement sits in one window, 2026-09-07 → 2026-09-18. **Zero disagreements from
2026-09-19 → 2026-10-19.** The practical blast radius is weekend and holiday boundaries, where no
same-day write corrects the row.

**Open item, not root-caused — but likely explained.** The 2026-09-07 → 2026-09-18 disagreement
cluster is not confirmed-fixed by this change or by any code path identified so far; treat it as
unresolved, not as covered by this fix. It most likely reflects the system being mid-refactor on this
exact mechanism during that window — `daily_snapshot.py`, `background.py`, and `positions.py` all had
multiple structural commits landing 2026-09-05 → 2026-09-18 (e.g. `9f58d943` "remove settlement
snapshots; broker.close_price as prev_close reference," `ec95b7db` "calendar-driven prev_close —
two-CTE on closed days," `b7b4d84c` "remove two-CTE snapshot query"). This is corroborating,
contemporaneous commit history, not proof of causation. Monitor with the `ltp`→`prev_close` comparison in the archived plan
([`.claude/PLAN.done37.md`](.claude/PLAN.done37.md)).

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

**Market open/close determination — one call path for display routes; order paths prewarmed
(2026-10-20; prior round `0b203d07`, `fdfa37a5`, `9e591248`, `0cabb3ec`, `a7c3375f`, `0e304f40`;
this round `691a7373`, `274019bb`, `59b4c01b`, `634ce8e4`, `940debd2`, `b79cfbb0`, `eb94f67e`,
`c6a947c7`, `c0fabec3`, `eae36fca`)** —
"One path" means one function with one kwarg set, not one literal helper. Canonical helper:
`_segment_is_open(seg_cfg, now)` ([`date_time_utils.py:304`](backend/shared/helpers/date_time_utils.py#L304))
over `is_market_open()` ([`:217`](backend/shared/helpers/date_time_utils.py#L217)).
**Scope of the one-path claim**: it covers the display, status, quote and movers routes listed
below. Order placement, template attach, chase, the agent close-all action and
`market_hours`-scheduled agents did NOT use `_segment_is_open()`. They gated on
`agent_engine.py` `_ae_segment_flags` until the fix described under "Order-path gate status" below.
- **Routed through `_segment_is_open()`** with YAML-shaped config: `/market/status`
  (`routes/market.py` `_compute_market_status`, [`:177-178`](backend/api/routes/market.py#L177)),
  quote gate (`routes/quote.py` `_is_exchange_segment_closed`), watchlist movers gate
  (`routes/watchlist.py` movers handler, [`:1404-1405`](backend/api/routes/watchlist.py#L1404)).
- **Direct `is_market_open()` with gate-shaped dicts** from `_get_segments()`. These pass the same
  `exchange=`, `evening_open_on_holidays=`, `special_sessions=` kwargs but keep each gate's own
  `hours_start`/`hours_end` (the per-date `exchange_schedule` window) instead of the YAML `sessions`
  list: `background.py` `_perf_probe_open_segments` and `_watchdog_check_market_open`, and the
  `routes/simulator.py` guards (`_markets_currently_open`, `_market_hours_block_check`). Commit
  `fdfa37a5` exists because the first pass would have replaced these hours with the YAML sessions
  and broken per-date accuracy.
- **Holiday-branch weekday guard**: the evening-open rule in `is_market_open()` now requires
  `today.weekday() < 5` ([`date_time_utils.py:291`](backend/shared/helpers/date_time_utils.py#L291)).
  Before, a weekend holiday on an evening-open segment read "open" from 17:00.
- **Former gap, fixed 2026-10-20 — `agent_engine.py` `_ae_segment_flags`**. This was NOT a safety
  net layered on a correct check. It was the REAL market-open gate for ticket orders, basket
  orders, GTT/wing template-attach, chase, the agent close-all action, and the `market_hours`
  schedule gate in `run_cycle`. Those sites reached it via `_symbol_exchange_open()` over
  `_build_context()` → `_ae_segment_flags()`. It never honoured `evening_open_on_holidays` or
  `special_sessions`, so it falsely rejected a genuinely open MCX evening session on an NSE holiday
  (live-reported 2026-10-20). Two parts:
  (1) `_ae_segment_flags` now threads `sessions=` / `evening_open_on_holidays=` into
  `is_market_open()`, via `_ae_resolve_matched_window()` (which session window governs the clock, so
  `minutes_since_{prefix}_open` anchors to the real open — 17:00 on a holiday evening, not 09:00) and
  `_ae_had_session_today()` (calendar-only `_closed` check, no probe). The live-probe fallback this
  path used to hit on holidays is removed; it never covered `evening_open_on_holidays` either.
  (2) `special_sessions=fetch_special_sessions(holiday_exchange)` is wired into the same call. The
  DB-backed read cannot be made synchronous from the main loop: `run_on_main_loop()`
  (`backend/shared/helpers/write_queue.py`) cannot block-wait on a coroutine scheduled on the loop it
  is already running on. So the gap is closed by prewarming from async callers, not by the sync path.
  The caches key on `timestamp_indian().date()`, not `date.today()` — the prod/dev server runs on
  UTC (`timedatectl` confirmed), so a system-local key would mis-key the cache every night in the
  IST 00:00–05:30 window.
- **`_EXCHANGE_TO_SEGMENT` was missing `NCO`** (`agent_engine.py`, `_EXCHANGE_TO_SEGMENT`; fixed in
  `a7c3375f`). Every other MCX/NCO call site treated `NCO` like `MCX`; this dict did not, so
  `_symbol_exchange_open("NCO", ctx)` always returned `False`. Every NCO order, basket leg, GTT-wing
  attach and chase was unconditionally rejected as "market closed". Fixed by adding
  `"NCO": "commodity"` — an operator-visible, real-money-path change (NCO now gates on time).
- **Order-path gate status, per call site (no shared denominator — each line is its own status):**
  - Ticket — `_ticket_gate_market_hours_and_align_price()` (`routes/orders_place.py`): **closed**.
    Awaits `_prewarm_special_sessions_for_exchange()` before the sync `_build_now_ctx()`.
  - Basket — per-leg LIVE gate in `routes/orders_basket.py`: **closed**. Same helper, awaited
    inside the leg loop before `_bk_now_ctx()` (commit `0cabb3ec`).
  - Chase — `_chase_order_impl()` (`algo/chase.py`): **closed**. Same helper, awaited before its
    `_symbol_exchange_open` call.
  - Template-attach offhours wing gate — `_check_offhours_wing_gate()` (`algo/template_attach.py`,
    plain `def`). Its only caller, `_apply_template_to_order_impl()` (async), awaits
    `_prewarm_special_sessions_for_exchange(parent_exchange)` immediately before calling it
    (`59b4c01b`, cleaned up in `634ce8e4`). **Closed via the caller**, not the gate. (**REMOVED —
    Bracket/Template/GTT, T3.1–T3.4, 2026-11**: `template_attach.py` and this gate no longer exist;
    historical record only.)
  - `market_lifecycle.py` `poll()`: **closed**, and the highest-stakes site because it drives
    `close_settled` and `daily_book` snapshot writes. A cold-cache fail-open here would hide a
    DB-confirmed MCX evening closure and fire a spurious `mcx:open` → `close_settled` cycle. Added
    in `691a7373`. It awaits `fetch_special_sessions_async(segment["exchange"])` DIRECTLY for each
    exchange, not via `_prewarm_special_sessions_for_exchange()`. The helper resolves through
    `holiday_exchange`, so the synthesized `cds` entry (raw key `"CDS"`, `holiday_exchange` `"NSE"`)
    warmed the `"NSE"` key while `_exchange_is_open()` read `"CDS"` — CDS stayed cold. Corrected in
    `274019bb`.
  - `apply_plan_live` (`algo/template_attach.py`): **never exposed**. It is reached only via
    `asyncio.to_thread(apply_plan_live, ...)` in `_route_apply_path()`. It runs in a worker thread,
    so `run_on_main_loop()`'s self-deadlock guard never applies and its blocking DB read proceeds
    normally. Earlier docs listing it as exposed were wrong. (**REMOVED — Bracket/Template/GTT,
    T3.1–T3.4, 2026-11**: `apply_plan_live`/`template_attach.py` no longer exist; historical record
    only.)
  - `_exchange_open_for_attach` (`routes/orders_place.py`): **deleted** in `b79cfbb0`. It was dead
    code with zero production callers, so it was never a real gate. Earlier docs listed it as a
    live ticket-gate call site, which was wrong.
  - `run_cycle` and `actions.py` (`_exchange_gate_passes`): **never exposed**.
    *Amended 2026-11-27: this "never exposed" claim is stale for the saved-agent action path.
    `_exchange_gate_passes()` ([actions.py:135](backend/api/algo/actions.py#L135)) does run for
    real exchange-targeted actions, and it had a context-key bug of its own. See "Expiry
    auto-close never reached the broker" under Critical math guards.
    `run_cycle` builds its context via `asyncio.to_thread(_build_context, ...)`, so the cold-cache
    path runs in a worker thread. `actions.py` reads the already-built context dict and does not
    fetch.
  - **4-site residual sweep, closed (2026-10-20, commits `7870d269`, `01bc5057`, `d5a4e70b`,
    `cef9312e`).** The 4 sites previously listed here as "accepted residual, not fixed" — the
    `routes/agents.py` dry-run (`_dry_run_context`), the `routes/watchlist.py` movers gate, the
    `routes/quote.py` segment check, and the `routes/simulator.py` guards — were all confirmed
    genuinely exposed (each reached from a coroutine already on the main loop, no
    `asyncio.to_thread` in between) and fixed with the same prewarm pattern used at the 5 order
    paths above. None turned out to be already-safe.
    - `_dry_run_context` (`routes/agents.py`): awaits the full-dataset `warm_special_sessions_cache()`
      once, before its inline `_build_context(now)` call — a dry-run builds context for every
      segment at once, so it doesn't know a single target exchange in advance the way the
      per-exchange helper needs.
    - `_get_movers_rows` → `_movers_probe_market_state` (`routes/watchlist.py`): new
      `_movers_prewarm_special_sessions()` awaits the `equity` and `commodity` segments' own
      `holiday_exchange` values directly, mirroring `market_lifecycle.poll()`'s direct-await
      pattern rather than `_prewarm_special_sessions_for_exchange()`'s `_EXCHANGE_TO_SEGMENT`
      round trip.
    - `batch_quote` / `batch_sparkline` (`routes/quote.py`): new `_qt_prewarm_special_sessions()`
      re-implements `_qt_is_seg_open()`'s own exchange-membership match rule (segment `exchanges`
      list, falling back to `holiday_exchange`) instead of routing through
      `_EXCHANGE_TO_SEGMENT`, which can drift from this file's own match rule (e.g. it maps
      `NCO`/`BFO`/`BCD` to a segment this file's `exchanges` lists don't cover at all).
    - `_market_hours_block_check` / `_markets_currently_open` (`routes/simulator.py`, 5 call
      sites — `start_for_agent`, `start`, `start_run`, `replay_iteration`, `defaults`): new
      `_sim_prewarm_special_sessions()` awaits `fetch_special_sessions_async` directly on each
      `_get_segments()` entry's own `holiday_exchange` value. Deliberately NOT routed through
      `_prewarm_special_sessions_for_exchange()` — `_get_segments()` can return a GATE name
      (e.g. `"NON-MCX"`) as `holiday_exchange` when the `exchange_clock` cache is warm, a value
      `_EXCHANGE_TO_SEGMENT` does not recognise (would silently no-op). Both gates kept their
      existing sync signatures — converting them to `async def` would have rippled into all 5
      call sites plus the existing sync test suite for this file; each caller instead awaits the
      prewarm immediately before the sync call ("closed via the caller", same pattern as
      `template_attach.py`'s offhours wing gate).
    - The mitigation (`warm_special_sessions_cache()` at startup and after each daily refresh;
      `fetch_special_sessions()` no longer caches a guard-miss as `[]`) remains in place as a
      backstop for any other sync main-loop caller not yet identified.
- **Hardening rounds (items 5–9 of the 2026-10-20 audit), with their real behaviour:**
  - *Malformed NSE feed returns `None`* — `_fetch_mcx_evening_closed_dates()` (`broker_apis.py`)
    returns `None` on a network or parse failure AND on a malformed feed (missing, non-list, or
    empty `COM`). `background.py` only calls the upsert when the result `is not None`.
  - *Reconciliation guard* — `_upsert_mcx_evening_closed_sessions_coro()` skips its reconciliation
    DELETE and logs a warning when the fresh closed-set is empty and existing auto-rows exist. It is a
    second layer behind the `None` check. Fixed same day (`f279f956`): the guard now tests
    `non_weekend` (the weekday-filtered set that actually feeds the DELETE's stale-date computation),
    not the raw `dates` argument — a fetch whose closed dates all fall on a weekend used to pass the
    guard and reconcile away every existing row anyway, despite `dates` itself being non-empty.
  - *IST keying in holiday caches* — `fetch_holidays()` Tiers 1/2 and `_read_market_holidays_async()`
    key on the IST date or year (`timestamp_indian()`), not system-local `date.today()`. Same bug
    class as the special-sessions cache.
  - *Failure logs at WARNING* — prewarm and warm-cache failures log at `warning`, not `debug`.
    Tradeoff: during a persistent DB outage, `market_lifecycle.poll()` alone can log up to 3 warnings
    per 30s poll (NSE, MCX, CDS). Failures are deliberately never cached, so each poll retries.
  - *Segment flags honour overrides* — `_ae_segment_flags()` computes `{prefix}_closed` and
    `minutes_since_{prefix}_open/close` against a `special_sessions` row that applies today. A
    zero-width row means no session today. A real window anchors to its own start and end. **Dormant:
    no live reader of these keys exists.** The `minutes_since_open` grammar token reads
    `alert_state['session_start']`, not the context dict, and `sim/driver.py` overrides replace the
    values rather than reading them. The fix is correct for the context dict (admin introspection,
    future consumers), but it changes no operator-visible behaviour today.
- **Known limitation — same-day edits.** Same-day operator edits to `market_special_sessions` are not
  picked up until a restart or the next 05:30 refresh. Per-call prewarm returns early on a same-day
  cache hit, so it does not help here. Adding an admin cache-bust endpoint is a feature, not
  implemented.
- **Both cache functions** (`fetch_special_sessions`, `fetch_special_sessions_async`) only cache a
  successful query, even an empty one. A DB failure returns `[]` without caching.
- **Remaining unreconciled mechanism**: `exchange_clock`'s DB-schedule open/closed signal, which
  drives EOD scheduling. It is the one fifth mechanism still outstanding, flagged for a future pass.
- **Fixed, same day — dry-run `any_market_open` was always `False`** (`4e04e499`). `_dry_run_context()`
  (`routes/agents.py`) computed `any_market_open = any(s.get("open") for s in
  base.get("segments", []))`. `_build_context()` never emits a `segments` key; it emits flat
  `nse_open` / `mcx_open`. Every `schedule="market_hours"` agent was reported as blocked by
  `_check_dry_run_gates()` regardless of real market state, and the dry-run response's `segments`
  field was always empty. The production path was unaffected — `background.py` builds its own agent
  context WITH `segments`, and `run_cycle` derives `any_market_open` from `nse_open or mcx_open`. Now
  fixed the same way: `any_market_open=bool(base.get("nse_open")) or bool(base.get("mcx_open"))`.

**Simulator market-hours guard restored (2026-10-20, operator-visible behaviour change)** —
`_market_hours_block_check()` ([`routes/simulator.py:187`](backend/api/routes/simulator.py#L187))
imported `_build_segments` from `background.py`, a name removed in commit `7cd6c12c`. The guard raised
`ImportError` on every call. `_markets_currently_open()` ([`:240`](backend/api/routes/simulator.py#L240))
swallowed the error and returned `False`, so the guard never fired. **It now fires.** With
`simulator.block_during_market_hours` true (default true, [`simulator.py:209`](backend/api/routes/simulator.py#L209)),
starting a sim while any segment is open is refused with HTTP 409. Operators who relied on the
bypass must set `simulator.block_during_market_hours=false` on `/admin/settings`. Note that
`_markets_currently_open()` still masks any other exception as `False`.
- *Amended 2026-10-31 — default flipped back to `false`.* `SimDriver`'s own evaluation logic already
  ignores real market hours entirely, so blocking the START of a sim while a real exchange happens to
  be open was backwards — the engine's own internal clock is the only one that matters. Both read
  sites (`_market_hours_block_check()` and the `/defaults` response builder,
  [`simulator.py:220`](backend/api/routes/simulator.py#L220) / [`:806`](backend/api/routes/simulator.py#L806))
  now fall back to `False`, and the seeded default (`settings.py` `SEEDS`) matches. A one-shot migration
  (`_flip_sim_block_default_once()`, guarded by a `task_markers.`-prefixed marker so it runs exactly
  once per database) corrects any already-seeded row still sitting at the old `value="true"` default —
  `_upsert_seeds()` only ever syncs `default_value`, never `value`, so without this a pre-existing row
  would never pick up the new default. The gate mechanism itself (`/admin/settings` toggle, the 409
  response) is unchanged — an operator who explicitly wants the block can still turn it on.

**Abandoned `mode='sim'` orders now get a terminal status when a sim run stops (2026-10-31)** —
`SimDriver._internal_stop()` used to log the count of still-`OPEN` paper orders and discard
`self._paper`, leaving every one of those `AlgoOrder` rows stuck at `status='OPEN'` forever — both on
an explicit stop and on a mode-pill switch away from sim (`execution.py:_stop_drivers()` calls
`SimDriver.stop()`). Fix: `_sd_finalize_stale_open_orders()`
([`sim/driver.py:1230`](backend/api/algo/sim/driver.py#L1230)) iterates `self._paper.open_order_details()`
and calls `self._paper.cancel_paper_order(algo_order_id, source="sim_stop")` for each — the same
mechanism the operator Kill button and the MCP cancel tool already use (writes `status='CANCELLED'`
+ an `AlgoOrderEvent`). `_internal_stop()` calls this before `_revert_settings()`/the `sim_stop`
recording event, and uses its return value for the recording's `open_orders` count (re-querying
afterward would always read back 0 post-cancel). New cancel-source label `"sim_stop"`, added to
`paper.py`'s `_CANCEL_SOURCE_LABELS` dict alongside the pre-existing `"mcp"`/`"operator"` wording.
Invariant: stopping a sim run — explicitly, or via a mode-pill switch — never leaves a `mode='sim'`
order dangling at `OPEN`.

**Probe cost — monitor after deploy.** Sites that previously omitted `exchange=` (the simulator
guard and status, the ticker watchdog) can now trigger live Kite-quote probes. `is_trading_day()`
probes only when the calendar says closed (weekend or holiday), the clock is inside 09:00–23:30, and
an exchange is passed ([`date_time_utils.py:140-186`](backend/shared/helpers/date_time_utils.py#L140)).
Roughly once a minute per exchange, cached. If this becomes measurable, add a `probe=False`
passthrough to `_segment_is_open()`. **Not implemented.**

**MCX evening-closed holidays (2026-10-20; prior round `85f2ade1`, `53c8da80`, `61307c47`,
`125cbfea`; this round `09e53dd7`, `33e3aa18`)** — The NSE holiday-master `COM` entries carry
`evening_session` ("Open"/"Closed"). `_fetch_mcx_evening_closed_dates()`
([`broker_apis.py:3558`](backend/brokers/broker_apis.py#L3558)) returns the dates marked "Closed".
It returns `None` on any fetch, parse, or malformed-shape failure, which is distinct from a genuine
empty "nothing closed this year" result. `_upsert_mcx_evening_closed_sessions_coro()`
([`broker_apis.py:3633`](backend/brokers/broker_apis.py#L3633)) writes a zero-width
`market_special_sessions` row for each date: `exchange='MCX'`, `start_time = end_time = 00:00`. It
is read as closed all day by `is_market_open()`. Weekend dates are excluded (`non_weekend` in the
same function), because `next_market_open_ist()`'s weekend branch treats row existence as open.
Rows carry `source='nse_auto'`. The caller is `_task_holiday_refresh()` (`background.py`), which
calls the upsert only when the fetch result `is not None`.
- **`MarketSpecialSession.source`** (`backend/api/models.py`, `MarketSpecialSession`, comment near
  L2406): NULL or `"manual"` is operator-entered; `"nse_auto"` is auto-inserted. The ON CONFLICT
  clause updates only `source='nse_auto'` rows, so an operator Muhurat row is never overwritten.
  Migration: `_migrate_market_special_sessions_source()` ([`database.py:842`](backend/api/database.py#L842)),
  idempotent.
- **Reconciliation** (prior round): the upsert DELETEs any `nse_auto` row whose date is no longer in
  the fetch's closed-set — NSE revised that evening back to Open. Scoped to
  `exchange='MCX' AND source='nse_auto' AND start_time=end_time AND date >= today`, computed as a
  set-difference, never touching history or operator rows. It is gated on the fetch having succeeded.
  A failed fetch's empty result would otherwise wipe every real closed-evening row during an NSE
  outage. This round added the malformed-feed guard and a second guard that skips the DELETE when the
  fresh closed-set is empty but auto-rows exist. The known weekend-only edge is documented under
  "Hardening rounds" above.
- **Other gaps closed (prior round):** the upsert's failure path logs a warning instead of returning 0
  silently. `morning_session` was checked against the live feed: all 21 `COM` entries for 2026 carry
  `morning_session: "Closed"`, so there is no date where only the evening is closed. It stays
  unmodelled because there is nothing to model against. `_fetch_nse_holiday_master_json()`
  ([`broker_apis.py:3490`](backend/brokers/broker_apis.py#L3490)) memoizes a successful response for
  5s (`_NSE_HOLIDAY_JSON_MEMO`), so the two per-refresh calls cost one HTTP round-trip. Failures are
  never memoized.
- **Still open**: a COM-listed date is treated as an MCX holiday, so morning trading on such a date
  is closed both before and after this work. Whether the feed ever lists a morning "Open" on such a
  date is unverified.

**Conn-service tick forwarder killed nightly, never revived — LTP froze while Chg% moved (2026-10-19, commit 7bf11fac)** — In conn-service mode (`RAMBOQ_USE_CONN_SERVICE=1`, the prod/dev config), the 23:31 IST `_snapshot_stop_ticker()` ([`background.py:2972`](backend/api/background.py#L2972)) called a real `.stop()` on the API process's local `MmapTickReader`, cancelling `_poll_task` — the task that tails the shared-memory tick buffer and republishes ticks to the `/api/quotes/stream` SSE stream. The method's own docstring claimed no such effect existed in this mode. The 08:00 `_snapshot_restart_ticker()` ([`background.py:3002`](backend/api/background.py#L3002)) checked for a nonexistent `.restart()` method and never revived it. Broker-side ticks kept landing in the buffer, so the outage was invisible server-side: LTP froze on every symbol with no flash (flash is tick-driven), while Chg% kept moving (computed from the independent periodic positions poll). Deploys had been masking it by restarting the process; logs show it recurring most nights since 2026-09-19. Fix: the three `hasattr()` sites now branch on the canonical `is_cutover_on()` ([`client/__init__.py:32`](backend/brokers/client/__init__.py#L32)). In conn-service mode stop and unsub are true no-ops; restart calls `check_and_heal()`. `MmapTickReader.check_and_heal()` ([`mmap_ticker.py:160`](backend/brokers/mmap_ticker.py#L160)) restarts a dead or done poll task, logs `[MMAP-WATCHDOG]` once per dead→alive transition, and escalates with a second critical line on 3+ heals within 10 minutes. `start()` and `ensure_started()` ([`mmap_ticker.py:133`](backend/brokers/mmap_ticker.py#L133), [`:156`](backend/brokers/mmap_ticker.py#L156)) now restart a done-but-non-None task; previously only `None` was restartable. `_task_ticker_watchdog` ([`background.py:5698`](backend/api/background.py#L5698)) calls `check_and_heal()` every 30s in this mode, replacing a 300s no-op sleep. Frontend: `lastLiveTickAt` ([`quoteStream.js:54`](frontend/src/lib/data/quoteStream.js#L54)) is set only by real SSE tick and snapshot events — deliberately not `symbolTickCount`, which background polls also advance and which would have masked this failure. `tickStaleness.svelte.js` (75s threshold, [line 52](frontend/src/lib/data/tickStaleness.svelte.js#L52)) drives an amber `TICKS STALE@HH:MM` badge ([`RefreshButton.svelte:485`](frontend/src/lib/RefreshButton.svelte#L485)) plus one toast per staleness episode. Invariant: a local forwarder stopped by a scheduled job must have a restart path that calls a method which actually exists, and any freshness indicator must key off delivered ticks, never poll activity.

**Closed-window broker calls gated; nightly upstream WebSocket disconnect/reconnect in conn_service
(2026-10-28; one coordinated change, four parts)** — Four background loops made real broker calls
all night with no closed-window gate: `_task_order_poll`
([order_poll.py:278](backend/api/algo/order_poll.py#L278), 5 min), `_task_trail_stop`
([background.py:5909](backend/api/background.py#L5909), 30s), `_task_oco_pair_watcher`
([background.py:6446](backend/api/background.py#L6446), 5–15s) and `_task_funds_offhours`
([background.py:8046](backend/api/background.py#L8046), 30 min). The fix has four parts.
- **Closed-hours gate.** `_resolve_market_status_today()`
  ([background.py:311](backend/api/background.py#L311)) resolves each segment once per IST day into
  `_MARKET_STATUS_CACHE` ([:207](backend/api/background.py#L207)), keyed by
  `_MARKET_STATUS_CACHE_DATE`. It runs from `_hr_run_once()`
  ([:5196](backend/api/background.py#L5196)) right after `warm_special_sessions_cache()`, and lazily
  on the first call each day, so a process that starts after 05:30 still resolves.
  `task_markers.market_status_resolved_date` is a log-dedup marker only, not the gate. Each loop
  calls `is_any_segment_open_cached()` ([:418](backend/api/background.py#L418)) before its broker
  call: `_task_trail_stop` ([:5956](backend/api/background.py#L5956)),
  `_task_oco_pair_watcher` ([:6510](backend/api/background.py#L6510)), and `_task_order_poll`
  ([order_poll.py:314](backend/api/algo/order_poll.py#L314)), which runs after `is_engine_idle()`.
  The check FAILS OPEN. A cold or stale cache returns True, so a missed resolve costs one extra
  poll, never a missed stop. `is_segment_open_cached()` ([:369](backend/api/background.py#L369)) is
  the per-segment or per-exchange variant of the same check.
- **Funds reversal.** `_task_funds_offhours` ([background.py:8046](backend/api/background.py#L8046))
  no longer polls broker in the closed window. This reverses the earlier "poll because closed"
  design. Funds now freeze at the last value fetched before 23:31, which is the "Staleness
  indicator freeze rule" applied to funds. Nothing regressed: the overnight refresh fed a cache that
  the closed-hours route never read while closed.
- **Idle state at 23:31.** `_snapshot_stop_ticker()`
  ([background.py:3315](backend/api/background.py#L3315)) calls `_ticker_calendar_mark(...,
  connected=False, idle=True, reason="ticker stopped for the night at 23:31 IST")` in a `finally`
  ([:3363](backend/api/background.py#L3363)), in both conn-service and direct modes. See the
  amendment under "Ticker idle badge on non-trading days".
- **Conn-service WebSocket cycle, DB-calendar driven.** The upstream KiteTicker inside
  conn_service's own process is disconnected when the MCX quiet window opens (MCX close + 1 min,
  default 23:31 IST) and reconnected when the next session opens (default 08:00 IST). Neither time
  is hardcoded. Both come from `exchange_schedule` for the current IST date, via
  `resolve_mcx_gate_bounds(today)` ([calendar_gate.py:167](backend/brokers/service/calendar_gate.py#L167)).
  A date-specific override row, such as a DST-shifted MCX close, moves the real firing time. The
  table choice is deliberate. `_ds_tick_mcx_stop()` in `background.py` already decides "when does MCX
  close today" from `exchange_schedule` through `exchange_clock._effective_gate_rows("MCX")`. Reading
  the same table keeps conn_service agreeing with the main API process. `market_special_sessions`
  models whether a session exists at all, not its boundaries, so using it could split the two
  processes. The read is `_read_exchange_schedule_rows_async()`
  ([broker_apis.py:3237](backend/brokers/broker_apis.py#L3237)), a plain `async with async_session()`
  read. It deliberately does not use `exchange_clock`'s in-process cache, which only the main API
  process populates.
  - **Fallback.** A DB failure, or no usable row, returns the default 08:00 / 23:30 bounds. These are
    byte-identical to the old hardcoded values. A failure is never cached, so a transient outage
    cannot poison the rest of the day. A successful resolution is cached per IST date, so the DB is
    read at most once per day, not once per 30s tick.
  - **Where it is used.** `ticker_quiet_window_now()`
    ([calendar_gate.py:257](backend/brokers/service/calendar_gate.py#L257)) composes the bounds into
    the close+1 min / open check. `app.py` keeps the old name `_ticker_quiet_window_now()`
    ([service/app.py:794](backend/brokers/service/app.py#L794)) as an async delegator, so existing
    call sites and tests are unchanged. `_task_daily_ticker_cycle()`
    ([service/app.py:964](backend/brokers/service/app.py#L964)) is spawned from `_start_kite_ticker()`
    ([:295](backend/brokers/service/app.py#L295)), next to `_ticker_watchdog()`. Its disconnect
    branch is driven by `ticker_quiet_window_now()`. Its restart window runs from the resolved open
    time for five minutes, once per day. The 08:00 action `_restart_ticker_for_new_day()`
    ([:872](backend/brokers/service/app.py#L872)) reuses the token `_task_prewarm_tokens()` minted in
    the 05:45–05:59 window, reattaches the tick buffer and calls `ticker.restart()`.
  - **Gates.** Phase 1 of `_ticker_watchdog` ([:565](backend/brokers/service/app.py#L565)) and the
    inline boot connect ([:262](backend/brokers/service/app.py#L262)) both `await` the quiet-window
    check. `conn_should_attempt_connect()` is a day-level gate only, and would otherwise reconnect
    right after the disconnect. Log lines name no clock time, since an override day shifts the
    real time.
  - The tests that pin this are in
    `backend/tests/broker/test_ticker_daily_cycle_restart_resiliency.py`.
    `test_non_zero_width_mcx_override_shifts_the_window` covers the override shift, and
    `test_db_error_falls_back_to_default_never_earlier` covers the fallback. The file's parametrised
    cases bring the total to 25.
- **The plan's first assumption was unsafe.** The plan called `get_ticker().stop()` and
  `.restart()`. `stop()` calls Twisted's process-wide `reactor.stop()`, which sets `_reactor_dead`.
  `restart()` then returned at its own `_reactor_dead` guard, so it could never reconnect. Shipping
  the literal plan would have crash-looped conn_service every night: reactor dead, SIGTERM,
  systemd restart, forced Dhan/Groww re-logins, and two CRITICAL alerts. What shipped is
  `TickerManager.disconnect_keep_reactor()` ([kite_ticker.py:758](backend/brokers/kite_ticker.py#L758)).
  It runs the same `stop_retry()` / `close()` / drain / state reset as `stop()`, but never touches
  the reactor. It keeps `_tick_map`, `_subscribed`, the token and symbol maps and
  `_virtual_root_aliases`, because this is a same-account daily cycle, not a failover. `restart()`
  ([kite_ticker.py:832](backend/brokers/kite_ticker.py#L832)) now calls it. `start()` hands its
  connect to `reactor.callFromThread()` when the reactor is already running.
- This is separate from the local `MmapTickReader` forwarder stop/restart described in "Conn-service
  tick forwarder killed nightly, never revived" above. That path is unchanged.
- Invariant: a closed-window broker call is skipped by a cached clock-plus-calendar check that
  fails open. A scheduled nightly action never calls `reactor.stop()`. The quiet window is computed
  from the clock plus the DB calendar (`exchange_schedule`), never stored and never hardcoded.

**Expiry-day position freeze — snapshots persist until next market open** (2026-09,
commits 4fa0d711 + fd07dda3) — Once a F&O contract's expiry date passes, its final
`daily_book` position snapshot is frozen in the database and served in all views
until 08:00 IST next trading day. Why freezing is structural, not optional: during
the closed window (23:31→08:00 IST per "Market daily window" rule), the broker
WebSocket and API are disconnected, so `daily_book` is the ONLY data that exists —
deleting a frozen row destroys the sole copy available to serve. SSOT classifier:
`expiry_status()` in [`backend/api/algo/expiry_freeze.py`](backend/api/algo/expiry_freeze.py),
returns `not_expiry` / `frozen` / `refresh_eligible`. Uses contract expiry date,
the row's own 08:00-IST session boundary (same convention as
`_SESSION_ANCHOR_CUTOFF_TS_SQL`), and holiday-aware `next_market_open_ist()`.

  **Expired vs closed distinction:** A position is EXPIRED when the contract's OWN
  expiry date has passed; it gets frozen treatment. A position is CLOSED when the
  operator/algo squared off while the contract still had time left — these use the
  existing 7-day orphan sweep unchanged. Conflating them would resurrect every
  early-closed position as perpetually frozen.

  **DB/persistence pipeline** — Two bugs fixed in `backend/api/algo/daily_snapshot.py`
  and `backend/api/routes/positions.py`: (1) The 7-day orphan-sweep
  (`_delete_orphan_positions()` and `_delete_prior_orphan_positions()`) now checks
  `expiry_status() == "frozen"` before deleting, preventing premature row destruction.
  (2) New `kind='positions_empty'` marker from `_write_confirmed_empty_marker()` —
  written ONLY on broker-confirmed zero, never on failed/ambiguous fetches (links to
  Staleness rule's A1 fix) — ensures flat-account days get an anchor row so the
  orphan-sweep remains functional. (3) `_union_and_filter_expiry_frozen_rows()` prevents
  same-account fresh batches (a still-live symbol) from masking older frozen rows via
  the `latest_batch` CTE. Defensive backstop: `refresh_eligible` rows are excluded
  outright (not stale-marked), covering open-hours outages where `snapshot-fallback`
  is used.

  **Derivatives Exp-close tab** — `derivativesMath.js:annotateOptionCandidates()`
  falls back to `decomposeSymbol()` when `getInstrument(sym)` returns null (Kite
  purges expired contracts from its daily instruments cache), deriving optType/strike/underlying
  from symbol text alone. Expired legs forced unconditionally into the actionable
  `'close'` band without re-spotting to rolled-forward front-month (ITM/OTM fixed at
  settlement). Sibling instance of the earlier 2026-09 GOLDM regression fix in
  `pageLoad.js:buildCandidatePositions()` — same defect class ("silently vanishes when
  Kite purges contract"), different pipeline.

  **Live-fetch path now also expiry-filtered (2026-09-29, commit ec774d40, amends
  existing entry)** — The existing `expiry_status()` classifier was wired only into
  the closed-hours DB-snapshot serving path (`positions.py:_positions_snapshot`), not
  the live broker-fetch path (`positions.py:_fetch()`). The module's own docstring
  assumed the live-fetch "naturally stops returning an expired contract" once market
  reopens — but live incident confirmed this assumption was FALSE. Expired MCX option
  contracts (e.g. `GOLDM26SEP148000PE`) were returned as non-zero-quantity live positions
  with wrong P&L, even though their `price_source: "snapshot_settled"` field showed the
  system already knew the pricing was stale. Fix: new `is_live_row_past_freeze_window()` in
  [`backend/api/algo/expiry_freeze.py`](backend/api/algo/expiry_freeze.py) — distinct from
  `expiry_if_closed_on_own_expiry_day()` (which requires persisted `daily_book` history);
  fast no-I/O path when symbol doesn't parse as F&O or expiry hasn't passed yet; only
  consults `next_market_open_ist()` once expiry has actually passed. Applied via new helper
  `_filter_expired_live_rows()` in `positions.py:_fetch()` immediately after `raw =
  pd.concat()`, BEFORE enrichment/hygiene so filtered rows never corrupt account/symbol
  P&L rollups. Defensive hardening also added to `background.py:_preload_db_lkg_cache()`.
  Invariant: both DB-snapshot and live-fetch paths now check expiry status; no path can
  leak an expired contract with stale pricing into live account totals.
  - *Residual, 2026-10-23 (see commit `a2f21798`, 3A):* the live-fetch filter above approximated an
    MCX future's expiry as the last Thursday of its month. It now reads the real per-contract expiry
    via `_mcx_future_real_expiry()`, which is documented under "MCX base-metal futures dropped from
    live positions" in Critical math guards. `expiry_if_closed_on_own_expiry_day()`, the
    closed-hours sweep classifier, still uses the approximation. Out of scope for that fix; it is an
    open item.

**WebSocket subscription** — `MODE_LTP`, event-driven push. All brokers (Kite, Dhan, Groww) use the **same KiteTicker WebSocket** — there is no Dhan or Groww WebSocket. LTP for Dhan/Groww positions is delivered via KiteTicker after the instrument token is resolved from (tradingsymbol, exchange). **Critical: always use `subscribe_with_sym([(token, symbol)])` to subscribe**, not bare `subscribe([token])`** — bare subscriptions never populate the ticker's `_token_to_sym`/`_sym_to_token` mapping, causing every tick to publish with `sym=""` and be silently dropped by symbol-keyed frontend consumers until the next 5-min background cycle rediscovers the instrument. New instrument from order fill: use `_subscribe_filled_pairs()` helper (`backend/api/routes/orders.py`) to resolve (symbol, exchange) to instrument token and subscribe immediately — this canonical path now covers Kite/Dhan/Groww postbacks, admin reconcile sweep, open-order watchdog, and chase's terminal-fill detection. Full design: memory `project_websocket_design`.

**Dhan/Groww order detection** — Fill detection relies on broker webhooks + periodic book poll. Kite webhooks are reliable. Dhan webhook (`/dhan_postback`) must be manually configured in the Dhan partner dashboard — if not configured, fills are detected only at the next 5-min `_task_performance` poll. Groww webhook support is uncertain (Groww may not send postbacks). Verify Dhan webhook URL is set to `https://ramboq.com/api/orders/dhan_postback` in Dhan's partner portal before relying on immediate fill detection. The 5-min book poll is the guaranteed backstop for all brokers.

**Postback authentication (2026-09 orders-page council audit, fixed)** — `/dhan_postback` and `/groww_postback` (`backend/api/routes/orders.py`) previously had `guards=[]` with no authentication at all — Kite's postback verifies a real HMAC signature (`orders_postback.py:_pb_verify_signature`), Dhan/Groww don't sign their payloads so there was nothing to check. Fixed via `_pb_verify_shared_token()`: a shared-secret query-string token, stored as `dhan_postback_token`/`groww_postback_token` in `secrets.yaml` (already generated and set on local + prod + dev as of this fix). **Remaining operator action**: append `?token=<secret>` to the webhook URL configured in each broker's own partner dashboard (Claude has no access to those dashboards) — until that's done, the token check still passes (brokers aren't sending it yet) but isn't actually being enforced end-to-end. If the secret key is ever absent from `secrets.yaml` (e.g. a fresh environment), verification fails OPEN, not closed, and logs one CRITICAL line per broker per process start so the gap can't be silently missed. Also hardened: `_pb_fallback_lookup_row`'s account-less fallback match (Groww's payload carries no account at all) now narrows candidate `AlgoOrder` rows to accounts resolving to the SAME broker via `_broker_id_for()`, instead of matching across every account platform-wide.

**Position-refresh immediacy (2026-09 orders-page council audit, fixed)** — two gaps found in the "call position APIs immediately after a fill" pipeline. (1) `_positions_refresh_after_fill` (`orders.py`) polls `fetch_positions()` up to 5× over ~7s after a fill, but called it with no `force_refresh` — the function is memoized behind a 30s-TTL cache that only gets busted ONCE (synchronously, right before this poll starts), so every attempt after the first silently re-read the same stale result; `cur_qty` could never differ from `initial_qty`, the loop reliably timed out, and `positions_refreshed` essentially never fired in practice. Fixed: every poll attempt now passes `force_refresh=True`. (2) `_opp_live_handle_success` (`orders_place.py`, the ticket-placement success path) invalidated only the `"orders"` cache and scheduled no positions-refresh poll at all — that machinery lived exclusively in the postback fan-out, which is prompt for Kite but the ONLY path for Dhan/Groww (documented unreliable/manually-configured postback delivery), leaving their live orders with no backstop faster than the 5-min `_task_performance` poll. Fixed: the ticket-success path now also schedules `_positions_refresh_after_fill`, scoped to Dhan/Groww accounts only via `_broker_id_for()` — Kite is deliberately excluded since its own postback already triggers the same function promptly on a real fill; running it twice would just double broker calls for no benefit.

**Account pre-selector freeze — reactive stale-read in order modal (2026-09-28, commit ed3938db, CRITICAL)** — Order modal's account dropdown (`PageHeaderActions.svelte:_effectiveAccount`) was `$derived(resolveAccount(...))`, where `resolveAccount()` (`frontend/src/lib/data/accounts.js`) reads `localStorage` directly — a plain, non-reactive read. `$derived` only re-runs when a TRACKED reactive dependency changes, so `_effectiveAccount` computed once (the first time the accounts list loaded) and never updated again for the session; every later modal open silently reseeded from that frozen value regardless of which account the operator had since picked via `setRecentAccount()`. Live root-cause verified: operator picked account ZJ6294, modal reopened showing ZG0790. Fix: read the reactive `recentAccountStore`/`defaultAccountStore` (the same Svelte `writable` stores `setRecentAccount()`/`loadAccounts()` actually write to) directly inside the `$derived` instead of calling `resolveAccount()`. Invariant: never call a function that reads `localStorage`/a non-store singleton from inside `$derived`/`$effect` — bridge through a real Svelte store (or `$state`) so the dependency is tracked.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Order Ticket / Bracket-template re-wire — 4th and final decision, reverses a deliberate severance (2026-10-16, commits `abc3851f`→`78392599` series)** — On 2026-09-29 (commit `00f194d8`) the operator made a deliberate, explicit decision — after 3 prior reversals — to sever the Ticket tab from the Bracket/template system entirely ("make sure order ticket is not wired to template"): `SymbolPanel.svelte` stopped binding `templateId`/overrides into `<OrderTicket>`, `OrderTicket.svelte` dropped its `loadOrderTemplates()` fetch, and the real broker-submission payload (`placeCtx.templateId`, feeding `template_id` in the `/api/orders/ticket` POST body) was hardcoded to `null` UNCONDITIONALLY — Chain kept full functionality via its own binding, untouched. On 2026-10-16 the operator reported "what happened to bracket option in order ticket. it no longer shows" — initially treated as a regression and partially "fixed" by restoring just the visual toggle (shell-level render) — but since the underlying `templateId`/override bindings were still severed, that toggle had **zero effect on real orders**: picking a Bracket on the Ticket tab never actually attached anything. Once the full history was surfaced, the operator made their 4th and final call: "fully re-wire it," **and** "keep bracket before draft on the same row" with Bracket/Draft mutually exclusive (auto-switch the other off). Final design:
- `SymbolPanel.svelte` → `<OrderTicket>`: `bind:templateId={_sharedTemplateId}` + the 4 override binds restored (mirrors Chase/ChaseAgg's existing binding pattern); `onSelectDefault`/`onSelectNone`/`onSelectTemplate` callback props wired to the shell's `_onTemplSelectDefault`/etc. (same handlers Chain already uses — extracted so Chain's and Ticket's copies can never drift independently).
- `OrderTicket.svelte`: restored the `loadOrderTemplates()` fetch on mount (needed for `_selectedTemplate`/`_defaultTemplate`/`_nonNoneTemplates` to resolve) but deliberately did **not** restore the old `_autoSelectTemplate()` call — when embedded, the shell's own side/scope-tracking `$effect` is the single owner of auto-selecting a default; running both would be two competing writers to the same bound value. Submit payload reverted to `templateId: _isCloseOrder ? null : templateId` (was the unconditional `null`).
- The Bracket toggle (`<TemplateBar>`) now renders *inside* `OrderTicket.svelte` itself, on the same `.ot-chase-row` as CHASE/DRAFT, instead of at shell level — `_onBracketSelectDefault`/`_onBracketSelectNone`/`_onDraftToggleChange`/`_onBracketSelectTemplate` implement the mutual exclusion (Bracket ON turns Draft off and vice versa; both OFF is the normal rest state).
- **Critical gotcha, same architecture class as the account-freeze bug above**: `OrderTicket` stays mounted with `display:none` (not `{#if}`-unmounted) while Chain is active, specifically so its margin-preflight effect keeps running. Once `templateId` became a real shared binding again, OrderTicket's own pre-existing side/symbol template re-validation effect (the 2026-06-22 incident fix — `$effect` watching `_side`/`_resolvedSymbol`, resetting a stale `templateId` on scope mismatch) and its close-order-clears-template effect were *also* still running while hidden behind the Chain tab — silently resetting the SHARED `_sharedTemplateId` out from under Chain's own auto-selection logic on every Chain-tab side/symbol change. Fixed by gating both effects on `if (suspended) return;` (the same convention the pre-existing margin-preflight effect already uses) — only the visually active tab may touch shared template state. The `<TemplateBar>` markup itself is also gated with `{#if !suspended && ...}` (not left to the ancestor's CSS `display:none` alone) — otherwise a second, invisible `.oes-tpl-button` existed in the DOM at all times whenever Chain was active, and any selector's `.first()` (tests, future code) could resolve to the wrong one.
Invariant: when a component is kept mounted-but-hidden for background-effect reasons, every effect inside it that writes to *shared/bound* state must be gated on the same visibility flag — an effect reading only local state is safe to leave ungated, but one that writes to a value another visible component also owns is not. Tests: `e2e/order_ticket_template_toggle_regression.spec.js` (includes a network-interception test asserting a real `template_id` reaches `/api/orders/ticket` — confirmed to fail against the pre-fix severed code, the strongest guard for this exact class of bug).

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Basket leg tagged to a stale account after switching accounts mid-build (2026-11-18, commit
`c5dac304`)** — `OrderTicket.svelte`'s local `_account` mirror was a one-shot seed
([:1532-1550](frontend/src/lib/order/OrderTicket.svelte#L1532)). Nothing re-synced it while the Ticket
tab sat hidden behind Chain (`display:none`, still mounted), so `_basketPayload()`
([:1784](frontend/src/lib/order/OrderTicket.svelte#L1784)) kept tagging new legs with the account from
before the switch. Fix: a continuous re-sync effect
([:1562-1566](frontend/src/lib/order/OrderTicket.svelte#L1562)) mirrors OptionChainTab's inbound-prop
sync. The pre-existing account echo effect ([:1574](frontend/src/lib/order/OrderTicket.svelte#L1574))
now returns early on `suspended`, so a hidden tab cannot push its stale value back to the shared
account. Also, `OptionChainTab.svelte`'s `_mergeIntoBasket`
([:594](frontend/src/lib/order/OptionChainTab.svelte#L594)) and `_netAgainstBasket`
([:618](frontend/src/lib/order/OptionChainTab.svelte#L618)) match keys now include `account`, not only
`sym` + `side`. Re-pressing +/- on an already-staged strike after an account switch no longer folds
into, or nets against, the old leg's account. Invariant: an effect inside a mounted-but-hidden
component never writes shared account state, and a basket leg is matched and tagged by the account
it was staged under.

**Bracket default scope resolved one way on the Ticket tab; side-flip flash no longer claims a
re-arm (2026-11-01; commit `68f889a1`)** — Three places decided which scope the Bracket default
resolves against. They disagreed for a bare-underlying option order, where the operator picks a
specific CE/PE in the ticket but the `symbol` prop stays the underlying.
- `OrderTicket.svelte:_defaultTemplate` ([`OrderTicket.svelte:1015`](frontend/src/lib/order/OrderTicket.svelte#L1015)),
  the label the Bracket toggle displays, used the bare `symbol` prop. It now uses
  `_appliesToFor(_side, _resolvedSymbol || symbol)` ([:1026](frontend/src/lib/order/OrderTicket.svelte#L1026)),
  the same expression as the side/symbol re-validation effect.
- `SymbolPanel.svelte:_currentScope()` ([`SymbolPanel.svelte:1075`](frontend/src/lib/SymbolPanel.svelte#L1075)),
  which decides what a Default click arms on the Ticket tab with no basket legs. Its non-`preferLeg`
  branch now prefers `_ticketState.resolvedSymbol` ahead of `_localSymbol`
  ([:1109](frontend/src/lib/SymbolPanel.svelte#L1109)). That value comes from OrderTicket's existing
  `onTicketStateChange` payload, which now carries `resolvedSymbol`
  ([`OrderTicket.svelte:2047`](frontend/src/lib/order/OrderTicket.svelte#L2047)).
- The `preferLeg` branch (Chain tab or basket legs, [:1106-1108](frontend/src/lib/SymbolPanel.svelte#L1106))
  is unchanged. It is the 2026-09-30 fix and must not change.

Side-flip flash: the #16 flash ([`OrderTicket.svelte:3404`](frontend/src/lib/order/OrderTicket.svelte#L3404))
said "Bracket auto-updated for new side". That has been false since commit `2f60d39a` (2026-10-05,
"no implicit take-profit, no default ticket template"), which removed the re-selection from
`OrderTicket.svelte` and `SymbolPanel.svelte` together. The flash now reads "Bracket cleared for new
side". The re-validation effect ([`OrderTicket.svelte:1233`](frontend/src/lib/order/OrderTicket.svelte#L1233))
clears `templateId` on a scope mismatch, and nothing re-arms it. This was checked with `git log -S`
on the function and confirmed as deliberate recent policy, not the accidental regression an earlier
audit assumed. It was NOT reversed. `_autoSelectTemplate()`
([`OrderTicket.svelte:1165`](frontend/src/lib/order/OrderTicket.svelte#L1165)) stays a deliberate
no-op. Its comment cites `2f60d39a` and warns against restoring default-selection without a fresh
explicit operator decision.

Test: `frontend/e2e/order_ticket_bracket_scope_ssot_and_clear_policy.spec.js`. Source-level checks pin
the shared scope expression, the `resolvedSymbol` mirror, the `_currentScope()` branches and the
no-op `_autoSelectTemplate`. Behavioural checks cover a bare-underlying option order, the flash text
after a side flip, and the Chain branch being unaffected.

Invariant: the Bracket label, the re-validation effect and the Default-click target resolve one scope,
from `_resolvedSymbol || symbol`. A side flip clears the Bracket, and nothing re-arms it without an
explicit click.

**Known gap —** the same 2026-11-01 bracket audit (backend bracket execution, frontend bracket UI, and
the DSL where-filter) left further findings open and untriaged. This entry does not claim them fixed.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision. Retired: the template resolve behind the
> preview (`ticket_preview` is now a stub). Still live: `InstrumentsCacheMissError` typing.

**Ticket preview degrades instead of returning a 500 — Bracket preview survives a cold MCX
instruments cache (2026-11-02; commit `99bcf08b`)** — `POST /api/orders/ticket/preview`
([`orders.py:2730`](backend/api/routes/orders.py#L2730)) fires on every Chain-tab field change while a
Bracket template is armed. It calls `apply_template_to_order(..., apply_path="preview")` to resolve the
wing/TP/SL plan for display. It had no exception handling. Right after a `ramboq_conn` restart, the MCX
instruments cache can still be cold. The qty-oversize guard `_validate_exchange_qty_multiple`
([`base.py:29`](backend/brokers/base.py#L29)) then correctly raised `ValueError`. Nothing caught it, so
Litestar returned a raw 500. The restart window came from a KiteTicker Twisted-reactor crash-restart
loop in `ramboq_conn` ("ReactorNotRestartable"), which kept the cache cold for several minutes.
- **Fix.** A bare `Exception` now degrades to a structured `TicketPreviewResponse`: an empty plan,
  `wing_feasible=false`, and one `gtt_trigger_errors` entry from `_rco_preview_degraded_message()`
  ([`orders.py:1228`](backend/api/routes/orders.py#L1228)). That helper masks account codes, falls back
  to the class name when `str(e)` is empty, and truncates to 200 characters. A genuine `HTTPException`
  (422 broker-capability gate, bad template override) still propagates unchanged.
- The pattern matches `/spread-check` in the same class ("Always 200 with a structured result").
  The qty guard in `base.py` is unchanged. The endpoint is read-only, so the degrade cannot leave a
  partial write behind.
- Invariant: a read-only preview never returns a raw 500 for a transient resolver failure. A real
  validation outcome still does.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision. Still live: `InstrumentsCacheMissError` typing.

**Decision record — a retry wrapper around the Ticket preview's template resolve was built, found
unreachable, and removed; the degraded message now says "Recovering" (2026-11-02, uncommitted this
session)** — A retry layer around `apply_template_to_order` in `ticket_preview` (reusing the
`@recoverable` decorator pattern) was built, then removed. Reading the real code showed it could never
fire. `apply_template_to_order(apply_path="preview")` short-circuits before any broker call
(`_route_apply_path`, literal comment `# Preview short-circuit — never apply.`,
[template_attach.py:2956](backend/api/algo/template_attach.py#L2956)). It therefore cannot raise the
qty guard's `InstrumentsCacheMissError`. Its lot-size resolver
([`_resolve_lot_size_for_order`, template_attach.py:2782](backend/api/algo/template_attach.py#L2782))
already retries a cache miss once and degrades to `AttachResult.errors` on its exception paths.
- **What shipped.** `_rco_preview_degraded_message()`
  ([orders.py:1247](backend/api/routes/orders.py#L1247)) now leads with "Recovering — preview
  temporarily unavailable: " in place of "Preview unavailable: ". That path is genuinely reachable,
  because the broad except in `ticket_preview` fires for any failure. The underlying detail is still
  masked and truncated after the lead-in.
- **Typing, shipped independently.** `InstrumentsCacheMissError(ValueError)`
  ([base.py:29](backend/brokers/base.py#L29)) is raised only from the `lot_size<=1` branch of
  `_validate_exchange_qty_multiple` ([base.py:73](backend/brokers/base.py#L73)). That is the one
  transient condition a future caller might retry, because the cache self-warms within minutes. Sub-lot
  and non-multiple quantities stay plain `ValueError` and must never be retried. The existing
  bare-`ValueError` catches in the live, basket and chase placement paths still catch the subtype.
- Invariant: a retry or recovery mechanism must be verified reachable on the real failure path it claims
  to protect before it ships. This one was not. It was removed rather than left as misleading dead code.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Chain live-wing confirmation badge — a Bracket wing that fires live shows on its strike cell
(2026-11-02; commit `6fbbe205`)** — A Bracket wing/hedge leg is placed asynchronously, on parent
fill, by `_fire_template_attach_on_fill` → `apply_template_to_order` (`_chase_wing`,
[`template_attach.py:2274`](backend/api/algo/template_attach.py#L2274)). It is never placed at Submit
time, so nothing in the Chain grid confirmed a wing had fired. The operator had to check OrderBook or
Positions. A read-only `chain-leg-badge-live` on the strike cell now shows it.
- **Matching.** `SymbolPanel.svelte:submitBasket()` ([:2273](frontend/src/lib/SymbolPanel.svelte#L2273))
  calls `trackChainParentSubmission()` only for a live option leg that returned a broker order id.
  Paper, sim and replay never attach a real wing, so they are skipped. `computeLiveWingState()`
  ([liveWingBadge.js:111](frontend/src/lib/data/liveWingBadge.js#L111)) finds the parent's `AlgoOrder`
  id through `broker_order_id` or `superseded_broker_order_ids`. The wing row must carry
  `source === 'template_wing'` and a `parent_order_id` equal to that id. The literal is set in
  `_chase_wing` ([template_attach.py:2320](backend/api/algo/template_attach.py#L2320)). A bare
  `parent_order_id` match is not enough, because take-profit children carry the same parent id with
  `source='take_profit'`.
- **Staging isolation.** The badge map `_liveWingByKey`
  ([OptionChainTab.svelte:589](frontend/src/lib/order/OptionChainTab.svelte#L589)) is separate from
  `_basketLegByKey` ([:569](frontend/src/lib/order/OptionChainTab.svelte#L569)), which derives from
  `chainBasket`. A confirmed-live wing never enters the pre-submit array, so a later Submit cannot
  re-place it as a duplicate live order. The new modules do not reference `chainBasket`, `basketLegs`
  or `_localBasket`.
- **No new poll.** `pollOrderFillWatch()` ([orderFillPoller.js:67](frontend/src/lib/data/orderFillPoller.js#L67))
  already runs from the `(algo)` layout ([`+layout.svelte:826`](<frontend/src/routes/(algo)/+layout.svelte#L826>)).
  It now also writes its `fetchAlgoOrdersRecent(100, 'all')` result to `latestAlgoOrderRows`
  ([orderFillPoller.js:65](frontend/src/lib/data/orderFillPoller.js#L65)). The write happens before the
  broker-fetch early return, so a broker outage does not blank the feed.
- **Lifetime.** Tracking is module-level `$state` ([liveWingTracker.svelte.js:27](frontend/src/lib/data/liveWingTracker.svelte.js#L27)).
  It survives Chain close and reopen in the same tab, not a page reload. It is pruned after 30 minutes
  without activity (`WING_TRACK_PRUNE_MS`, [liveWingBadge.js:41](frontend/src/lib/data/liveWingBadge.js#L41)).
  A wing row in a dead status (REJECTED, CANCELLED, UNFILLED, CANCEL_FAILED) drops its tracked parent at
  once. OrderBook and Positions stay the permanent record.
- **Scope limit, not a bug.** Only the chase-routed LIMIT wing writes an `AlgoOrder` row with
  `source='template_wing'` (`_ta_live_place_wing` → `_start_wing_chase`,
  [template_attach.py:2416](backend/api/algo/template_attach.py#L2416)). A direct MARKET wing goes
  through `_place_wing_leg` ([:1866](backend/api/algo/template_attach.py#L1866)) and writes no row. Its
  only record is the parent's `attached_gtts_json`, so it never shows this badge. It is silent, not wrong.
- Invariant: a confirmed-live wing is shown read-only and never enters the staging array. The badge
  appears only for a wing row the backend actually created.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Chain Bracket scope change carries a Default forward and says so, instead of silently clearing
(2026-11-02, uncommitted this session)** — The `_lastSideScope` effect in
[SymbolPanel.svelte:1365](frontend/src/lib/SymbolPanel.svelte#L1365) re-resolves the armed Bracket on
every strike, CE/PE or side change. A Default-slot template that no longer fit the new scope was set to
`null` silently, so the operator saw the Bracket vanish with no explanation.
- **Chain tab only.** A Default that no longer fits is re-bound to the new scope's own default, read from
  the `_sideAwareDefault` derived that the explicit Default click also resolves against
  ([:1430-1432](frontend/src/lib/SymbolPanel.svelte#L1430)). If no default exists for the new scope, the
  Bracket clears. The Ticket tab branch stays a plain `null` with no flash. `OrderTicket.svelte`'s own
  side and symbol re-validation effect owns that same binding under the 2f60d39a "never re-arm" policy.
  Two effects writing one value with opposite policies would be a real bug.
- **Flash.** `_flashBracketScopeChange('switched' | 'cleared')`
  ([:1349](frontend/src/lib/SymbolPanel.svelte#L1349)) sets `_bracketScopeFlash` for 1.2 s. It renders as
  `.oes-bracket-scope-flash` ([markup :3168](frontend/src/lib/SymbolPanel.svelte#L3168), CSS
  [:5650](frontend/src/lib/SymbolPanel.svelte#L5650)), with the text "Bracket switched to default for new
  side" or "Bracket cleared for new side". The flash is gated to `_activeTab === 'chain'`.
- **Protected, unchanged.** A named (non-default) pick is never touched. A `none` choice stays `none`. A
  cold or cleared Bracket is never armed implicitly. The 2f60d39a policy still holds for all of these.
  This carries forward a Default the operator already armed, so it is not a reversal of 2f60d39a.
- **Test.** `frontend/e2e/bracket_scope_reset_pending_label_and_held_toast.spec.js`. These are
  source-level assertions. No live-reachable path exists in CI, the same precedent as the Chain
  live-wing badge spec.
- Invariant: a Chain-tab scope change never silently drops an armed Default. A named pick is never
  auto-changed.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Bracket status pill on the order card — Pending, Tmpl Hold, Active; one click releases a held exit
(2026-11-02, uncommitted this session)** — A filled order's Bracket exit (TP/SL and wing) was not visible
on its card. `OrderCard.svelte` now shows a three-state `.oc-bracket-pill`
([:409](frontend/src/lib/order/OrderCard.svelte#L409)), driven by `_bracketPillState(order)`
([:64](frontend/src/lib/order/OrderCard.svelte#L64)).
- **States.** `active`: `attached_gtts_json` is populated, so TP/SL are live at the broker. The tooltip
  shows the TP trigger from the live `gttLegs` prop, because the static `attached_gtts_json` entry carries
  no price. `tmplhold` (label "Tmpl Hold"): FILLED, no `attached_gtts_json`, and
  `hold_json.category === 'template_exit'`, via the shared `isHeldPendingReleaseState()`.
  `pending` (label "Pending") is the catch-all. It covers an order not yet FILLED and the brief post-fill
  async-attach race window.
- **Click.** Only `tmplhold` is clickable (`role="button"`). It calls `_releaseTemplateHold()`
  ([:50](frontend/src/lib/order/OrderCard.svelte#L50)), which calls `releaseHeldOrder()`. That is the same
  function `HeldOrdersCard.svelte` calls, so there is no second release path.
- **Styling.** Mirrors `ChaseCard.svelte`'s `.cc-mode` recipe: plain coloured uppercase text, no box or
  border. The colour ladder is sky (pending), amber `--c-action` (needs action) and green `--c-long`
  (done). All are existing tokens.
- **Upstream gap, fixed.** The broker and algo row-merge in
  [OrderBook.svelte:349](frontend/src/lib/OrderBook.svelte#L349) and
  [LogPanel.svelte:952](frontend/src/lib/LogPanel.svelte#L952) passed only the chase fields through. It
  now also passes `template_id`, `attached_gtts_json` and `hold_json`. Before this, a live order that
  reached the broker book lost all three on merge, which silently blanked this pill and the toast in
  "Template-exit hold toast" below.
- **Scope.** TP and SL stay broker GTT orders and are not chased. This is display and one-click release
  only. No execution path changed.
- Invariant: the pill state is derived from the row's own fields. Only a real `tmplhold` state can release,
  and it goes through the same release call the Held Orders card uses.

**Chase countdown column minimum-width guard on mobile (2026-10-16, commit de68fbda)** — The age/countdown column in `ChaseCard.svelte` had no minimum width (`minmax(0, 0.6fr)`), allowing it to shrink to unreadable slivers on narrow mobile viewports competing with 8+ other columns and a locked-minimum kill button. Fixed by setting `minmax(2.1rem, 0.6fr)` in both `.cc-row` and `.cc-compact .cc-row` grid templates.

**ChaseCard header-drawer column floors on mobile (2026-10-23; commit `bcb9bad6`, amends the entry
above)** — The age-column floor above was the only column with a locked minimum. In the non-compact
grid (`compact={false}`, the header drawer and `/orders` mount), `side`, `qty` and `att` still
collapsed to a single ellipsized character on a ~360px panel. A measurement pass also showed `limit`
and `mode` clipping, which the original finding had not named. Every track in the non-compact
`.cc-row` now has a content-derived floor
([`ChaseCard.svelte:729-744`](frontend/src/lib/order/ChaseCard.svelte#L729)). When the container is
narrower than the sum of the floors, the existing `.cc-grid` `overflow-x: auto` takes over and the row
scrolls. Nothing changes above ~460px. The compact `.cc-row` override
([`:754-760`](frontend/src/lib/order/ChaseCard.svelte#L754)) keeps its `minmax(0, …)` tracks, because
compact cards are not in the drawer. Invariant: a grid track may not squeeze its content past
legibility. Overflow scrolls instead.

**Chase, Draft and Hedge are disabled, never hidden, while the other is on — layout must not shift
(2026-11-28; supersedes the 2026-10-23 "Chase hidden (not greyed) while Draft is on" rule, commit
`75685b7b`)** — Operator (2026-10-23): "when submitting draft order, chase is getting invoked." A live
DB query on prod and dev found no `mode='draft'` `AlgoOrder` row ever created; both draft-submit paths
return before any chase or broker call. Operator (2026-11-28): "when draft mode is on, chase still
should be displayed but disabled ... to make sure the front end layout doesn't shift." Current behaviour:
- **Chain tab** ([OptionChainTab.svelte](frontend/src/lib/order/OptionChainTab.svelte)). The CHASE
  cluster always renders ([:1481](frontend/src/lib/order/OptionChainTab.svelte#L1481)). While
  `draftMode` is on it takes `.oes-chase-protected` (greyed, [:2160](frontend/src/lib/order/OptionChainTab.svelte#L2160))
  and the native `inert` attribute. The CHASE label drops to `tabindex=-1` ([:1481-1489](frontend/src/lib/order/OptionChainTab.svelte#L1481)).
- **DRAFT checkbox** is `disabled={hedgeOn}` ([:1524-1530](frontend/src/lib/order/OptionChainTab.svelte#L1524)).
- **HEDGE checkbox** is `disabled={draftMode || _hedgeUnsupportedBfo}` ([:1557-1563](frontend/src/lib/order/OptionChainTab.svelte#L1557)).
  `_hedgeUnsupportedBfo` also disables Hedge for SENSEX/BANKEX ([:251](frontend/src/lib/order/OptionChainTab.svelte#L251)).
- **Draft wins.** Turning Draft on forces `hedgeOn` false in a `$effect` ([:159-161](frontend/src/lib/order/OptionChainTab.svelte#L159)).
  This covers a Draft change from the Ticket tab, since both share `draftMode`.
- **Hedge does not force Draft off.** Hedge ON disables the DRAFT checkbox instead. `hedgeOn` is local
  state, and an enabled HEDGE checkbox can only be clicked while Draft is off. No path leaves both on.
- **Ticket tab** ([SymbolPanel.svelte](frontend/src/lib/SymbolPanel.svelte)). The CHASE cluster is gated
  on order type only (`_chaseEnabled`, [:1390](frontend/src/lib/SymbolPanel.svelte#L1390)). It is hidden
  for MARKET and SL-M orders, which is unrelated to Draft. Draft ON adds `.oes-chase-protected`
  ([:2522](frontend/src/lib/SymbolPanel.svelte#L2522), CSS [:4449](frontend/src/lib/SymbolPanel.svelte#L4449)),
  the same greyed, inert treatment. The DRAFT toggle renders at [:2578-2586](frontend/src/lib/SymbolPanel.svelte#L2578).
  Hedge is Chain-only.
- The BRACKET grey-not-hide treatment is gone with the Bracket removal (see the "REMOVED — Bracket/Template/GTT"
  entries).
- The shared `.oes-common-submit` button no longer shows an "Add to Payoff" label. While Draft is on its
  tooltip reads "Add legs to payoff chart (no broker order)" ([SymbolPanel.svelte:3092](frontend/src/lib/SymbolPanel.svelte#L3092)).
  A single staged leg gets the standard `formatSubmitLabel` like every other mode. A multi-leg basket
  keeps the plain "Submit".
- Invariant: while Draft is on, Chase is displayed inert and never unmounted. Draft and Hedge are never
  both on, and neither control is hidden by the other, only disabled.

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

**Chain ITM wash hue swapped — CE is now orange, PE is now green (2026-10-25, commit `14e64d68`,
explicit operator override of the entry above's predecessor)** — A 2026-09-30 fix had deliberately
aligned the ITM cell washes to the header colors (CE=green, PE=red). This reverses that: ITM calls
(`.chain-row-itm-call .chain-td-ce`/`.chain-td-strike`) now wash orange (`--algo-orange`, rgb
251,146,60); ITM puts (`.chain-row-itm-put .chain-td-pe`/`.chain-td-strike`) now wash green
(`--algo-green`/`--c-long`, rgb 74,222,128) — both reused, no new tokens. The weak/OTM-side
cross-tints swap the same way at their existing 0.015 alpha tier. This is a deliberate, confirmed
reversal of the prior documented decision, not a bug fix — do not "correct" it back without a new
explicit operator instruction. Same commit added a top edge to the ATM row's marker
(`frontend/src/lib/order/OptionChainTab.svelte`), migrated from literal `border-top`/`border-bottom`
to `box-shadow: inset 0 1px 0 …, inset 0 -1px 0 …` — a literal border would conflict with the row
above's own `border-bottom` under `border-collapse: collapse` (resolved by cell position, not by
visual strength, so the marker could silently lose in some browsers), and the old bottom-only
`border-bottom` marker was already being silently erased on desktop by an unrelated `@media
(min-width: 640px)` rule that strips `.chain-row > td { border-bottom: none }` for row-divider
removal. `box-shadow` isn't part of the table border model, so neither conflict applies; it renders
identically on mobile and desktop. `.chain-row-active.chain-row-atm`'s compound rule now carries both
edges explicitly, since `.chain-row-active`'s own equal-specificity `box-shadow` would otherwise fully
replace (not merge with) the ATM row's marker when a row is both ATM and active.

**Mobile page header never wraps; footer top-aligns; status pills stay whole (2026-10-23; commits
`b8e0ae0f`, `7d281276`)** — Three mobile overflow defects, all on the algo shell in
[`+layout.svelte`](<frontend/src/routes/(algo)/+layout.svelte>).
- **`.page-header` wrapped on narrow widths, on all 24 algo pages.** The header is
  `position: fixed`, and `.algo-content`'s padding-top reserves exactly one row. A wrapped second row
  therefore covered the page's first card. `AlgoTimestamp`'s shrink-and-scroll never ran, because a
  wrapping parent breaks the line using full max-content width. Mobile `.page-header-actions` also
  had `flex-wrap: wrap; flex-shrink: 1`, the opposite of the desktop rule.
  Fix: `.page-header` is `flex-wrap: nowrap` ([`+layout.svelte:2315`](<frontend/src/routes/(algo)/+layout.svelte#L2315>)).
  `.ats-root` is the only child that shrinks and scrolls. The button group is `flex-shrink: 0` on
  mobile too, so it stays pinned at every width.
- **Footer page-name centred against single-line brand text.** When the page name wrapped to two
  lines, it was vertically centred against the one-line brand. `.algo-footer` now sets
  `align-items: flex-start` at ≤640px ([`+layout.svelte:2461`](<frontend/src/routes/(algo)/+layout.svelte#L2461>)).
  Regression test added in `7d281276`.
- **Status pills and chips clipped at 360px.** `OrderCard`'s `.algo-status-pill` is
  `flex-shrink-0` ([`OrderCard.svelte:229`](frontend/src/lib/order/OrderCard.svelte#L229)), so the
  symbol side gives way instead of pushing the pill off-screen. `OrderBook`'s status-chip row
  ([`OrderBook.svelte:1104-1114`](frontend/src/lib/OrderBook.svelte#L1104)) scrolls horizontally
  rather than ellipsis-clipping "Rejected/Cancelled".
- Invariant: header overflow is absorbed by a shrinking child (AlgoTimestamp's scroll), never by
  wrapping the row. Button groups are always pinned and visible.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision. Only the BRACKET tooltip is retired; the CHASE
> and DRAFT tooltips remain live.

**Order Ticket Chase/Bracket/Draft click-to-pin tooltips (2026-10-16, commit bd2f0946)** — Added small "(i)" InfoHint chips next to the CHASE/BRACKET/DRAFT labels in `SymbolPanel.svelte`, `TemplateBar.svelte`, and `OrderTicket.svelte`, separate from their own toggles so help-seeking clicks don't flip real order behavior. Chase tooltip displays per-tier wait times from `backend/api/routes/orders_helpers.py:_live_chase_config` (low=30s/30 attempts, med=20s/20 attempts, high=10s/10 attempts). Test: `frontend/e2e/order_ticket_chase_bracket_draft_tooltips.spec.js`.

**Order pill never showed or updated its limit price — a resting order's `average_price: 0` read as a
fill (2026-11-18, commit `db3756af`)** — `OrderCard.svelte`'s `_filled`
([:123](frontend/src/lib/order/OrderCard.svelte#L123)) was `order?.average_price ?? order?.fill_price ??
null`. `??` only falls through on null or undefined, so an OPEN order's genuine `average_price: 0.0`
counted as a real fill. The chip then always preferred `_filled` (rendering "0.00") over the
chase-updated `_limit`, for the whole time the order stayed OPEN. Fix: a value counts as a fill only
when `Number(...) > 0`. The same rule applies to the equivalent read inside `_slippage()`
([:139](frontend/src/lib/order/OrderCard.svelte#L139)). Invariant: a zero or missing average price is
never a fill price. An OPEN order displays its live limit.

**Order price tick-rounding carries floating-point residue (2026-09-28, commit 4c61e47f, CRITICAL)** — Order submission (`OrderTicket.svelte:_roundToTick`, line 1183; used by ticket, basket, chain, and modify routes) was snapping prices to the nearest tick but carrying genuine IEEE 754 floating-point residue from that snap operation. Example: 590.80 @ tick 0.05 snapped to 590.8000000000001 (before rounding), sent directly to Kite → rejected with "invalid price / decimal places" error. Live incident verified on multiple orders. Fix: after snapping to tick via `Math.round(px / tick) × tick`, re-round the result to the tick's own decimal precision: `Number(result.toFixed(decimalPlaces))`. Also applied in `backend/api/routes/orders_helpers.py:_align_price_to_tick` for POST endpoint validation. Invariant: tick-snap results are always rounded to the tick's own precision before transmission to broker.

**Order-lifecycle races — final-status guards and locking (2026-09-28, commit 97ed1c8c)** — Five linked defects across postback fan-out, chase cancel-and-replace, admin reconcile, and take-profit armature converged around race windows during order fills. Key invariants:

- **Final-status write guard** — `backend/api/models.py` defines two status sets: `ALGO_ORDER_TERMINAL_STATUSES` (the full lifecycle vocabulary, informational) and the narrower `ALGO_ORDER_FINAL_STATUSES` (`{FILLED, REJECTED}` only) — the set every status-writer actually guards against. Deliberately EXCLUDES `CANCELLED`/`CANCEL_FAILED`/`UNFILLED`: a failed cancel can still have a broker-side order resting live that fills later, so a genuine late FILLED from those states must still apply — only FILLED (can never un-fill) and REJECTED (broker refused it outright) are truly final. `_sync_apply_row_status`/`_pb_apply_status_to_row` (`orders_postback.py`) and `_chase_terminal_update_db` (`chase.py`) each check `row.status in ALGO_ORDER_FINAL_STATUSES` before mutating and refuse (log + no-op) if so — an application-level guard on the read row, not a model-level `__setattr__` interceptor. Admin reconcile (`orders.py:list_active_chases`) deliberately does NOT get this guard — it's the repair path that must be able to correct stuck rows from broker truth.
- **SELECT...FOR UPDATE locking across all mutation paths** — Kite postback (`orders_postback.py:_pb_event_kite`), Dhan/Groww postback (`orders_postback.py:_sync_algo_order_rows`), chase's terminal update (`chase.py:_chase_terminal_update_db`), and admin reconcile's bulk scan (`orders.py:list_active_chases`) all lock the `AlgoOrder` row(s) via `.with_for_update()` before mutating, serialising concurrent fill detections and manual edits.
- **FIFO ledger writes on all fill paths** — Only the Kite postback path (`_pb_write_ledger_fills`) ever wrote FIFO ledger entries; Dhan/Groww postback, chase's own terminal-fill path, and admin reconcile all silently skipped it. Fixed: all four paths now call `_pb_write_ledger_fills` (orders_postback.py) after a row transitions to FILLED, so a strategy's lot ledger reflects every fill regardless of which detection path caught it.
- **Take-profit double-arm race fixed** — Parent order check (`already has child take_profit`) now runs INSIDE the `with_for_update()` lock, not before; prevents two concurrent fills racing past the existence check and creating sibling TP orders.
- **Partial-fill TP qty correction** — `_arm_take_profit` now threads `filled_qty` (actual quantity already filled, not the full `order.quantity`) through to the TP order quantity calculation, closing a window where a partial fill could arm a TP sized for the pre-fill quantity.
- **Take-profit product correction** — `parent_product` was defaulting to NRML in one code path and being threaded correctly in another. Fixed: both callers of `_arm_take_profit` (postback + chase) now pass `parent_product` explicitly, eliminating the default.
- **Chase offsetting-position guard** — Chase path now verifies the same offsetting-position guard the Kite postback path was already running (reject close-legs with opposite-sign position or quantity exceeding open), bringing all paths to parity.

**Cancel paths must call chase's mark_killed(), or chase silently re-places the "cancelled" order (2026-10-15, commit ecc829c8)** — Chase distinguishes operator-kill from broker auto-cancel via an in-process `is_killed(broker_order_id)` flag (`chase.py`), set ONLY by `mark_killed()`. Before this fix, `mark_killed()` was called ONLY from `_rco_kill_live_mode` (the dedicated `POST /chases/{id}/kill` route) — the admin `cancel_order` REST route, the agent-grammar `_action_live_cancel_order` action, and `_action_live_cancel_all_orders`'s fleet-cancel loop (`_al_cancel_broker_orders`) never called it. Result: cancelling a chase-managed order via any of those three paths got silently undone — chase's poll loop saw CANCELLED, `is_killed()==False`, took the `cancelled_continue` branch, and re-placed the order at a fresh price, leaving the operator believing the position was dead while chase kept working it. Fix: all three paths now call `mark_killed(order_id)` — BEFORE the broker cancel call, not after, since the broker's own `await` yields the event loop and a chase poll could land mid-cancel. Invariant: any operator-initiated cancel — UI, agent DO-action, or CLI — must call `mark_killed()` so chase never re-places a genuinely cancelled order. New `POST /api/orders/cancel-all` route (and the CLI's `cancel_all_orders(...)` bare statement, see Common Tasks) reuses the same `cancel_all_orders_scoped()` helper as the pre-existing agent action, so both get this fix for free.

*Amended 2026-10-23 (commits `fa70a893`, with its `chase.py` half in `6ba6936e`):* the Kill route (`kill_chase`,
[`orders.py:1988`](backend/api/routes/orders.py#L1988), which takes `algo_order_id`) used to resolve
its marker from a `broker_order_id` read at click time. If chase cancelled-and-replaced in that window,
the cancel hit a dead id and the row was wrongly stamped `CANCEL_FAILED`. The Kill route now marks the
algo-order id first, via `mark_order_killed()` ([`chase.py:687`](backend/api/algo/chase.py#L687)),
which survives a broker-id swap. The `mark_killed()` / `is_killed()` contract above still applies to
the other cancel paths.

**Chase live attempts, broker cancel throttling, superseded-row dedup, and header chase popup
(2026-10-23; commits `f008db13`, `ad4b7b0a`, `0033c0a0`, `63580cff`, `60ef55b0`, `b8e0ae0f`)** —
Four defects on the chase cancel-and-replace path, one entry because they share that cycle.
- **`AlgoOrder.attempts` was written only at the terminal transition.** An in-flight chase showed
  `attempts=0` for its whole life. `_ch_apply_broker_sync_fields()`
  ([`chase.py:1137`](backend/api/algo/chase.py#L1137), write at
  [`:1166-1167`](backend/api/algo/chase.py#L1166)) now writes `row.attempts` on every
  cancel-and-replace sync, in the same call that already writes `last_attempt_at`,
  `next_attempt_at` and `current_limit`. Retry and cancel-confirmation logic is unchanged.
- **Kite and Groww `cancel_order` were unthrottled.** Chase calls `cancel_order` on every re-quote,
  and `place_order` was already rate-limited. Kite's `cancel_order`
  ([`kite.py:504`](backend/brokers/adapters/kite.py#L504)) now calls
  `_KITE_RATE_LIMITER.throttle("orders")` and wraps the SDK call in `_kite_exc`
  ([`:505-508`](backend/brokers/adapters/kite.py#L505)). Groww's
  ([`groww.py:1411`](backend/brokers/adapters/groww.py#L1411), inside `cancel_order` at
  [`:1399`](backend/brokers/adapters/groww.py#L1399)) calls `_GROWW_RATE_LIMITER.throttle("orders")`.
  Dhan is unchanged: its SDK proxy already throttles every call by bucket.
- **The superseded broker order rendered as a second "open" card.** During cancel-and-replace the
  old `broker_order_id` is no longer referenced by any `AlgoOrder` row, so until the broker's book
  caught up it appeared as an independent card next to the replacement. `OrderBook.svelte` keeps
  `_supersededBrokerIds` ([`:92-104`](frontend/src/lib/OrderBook.svelte#L92)) with a
  `_SUPERSEDED_GRACE_MS = 25_000` window, pruned each poll. A broker-only row matching a
  superseded id is suppressed ([`:255-267`](frontend/src/lib/OrderBook.svelte#L255)), and the new
  card shows a "repricing — previous order cancelling" note. Frontend only.
- **The header chase badge showed the event-history log, not the live view.**
  `OrderTimelineDrawer` has no countdown and no Kill. The popup now mounts
  `<ChaseCard compact={false}>` ([`+layout.svelte:1611`](<frontend/src/routes/(algo)/+layout.svelte#L1611>)),
  so the countdown and the LIVE/mode pill match "within order". Non-compact keeps the mode pill
  visible in an aggregated real-money view. The drawer shell owns the empty and error states
  (ChaseCard self-hides at zero chases), and the header count is bound to ChaseCard's `activeCount`
  so the number and the popup share one poll. `OrderBook`'s per-order "view timeline" still opens
  the event-log drawer, since terminal orders are not in ChaseCard.
- Invariant: a chase's `attempts` reflects the in-flight cancel-and-replace, and a superseded
  broker order must never render as an independent open order while its own cancel is pending.
  Any operator cancel path must also call `mark_killed()` (see the entry above).

**Chase robustness round 2 — fail-closed finalization, stuck/timeout detection, header drawer,
ChaseCard remount-loop fix (2026-10-23; commits `1d2e369e`, `fc77a8f8`, `7d68b8d4`, `a3ade9db`,
`06c4ee45`, `23651dd4`)** — Deepens the "Chase live attempts" entry above. Grouped by surface.
- **Finalization never guesses broker fate.** Every chase abort that leaves a broker order's fate
  unknown writes `CANCEL_FAILED`, not `REJECTED`. `REJECTED` is final, and every writer refuses to
  overwrite it (see `ALGO_ORDER_FINAL_STATUSES` under Order-lifecycle races). A later real fill on
  a genuinely-unknown-fate order was therefore permanently unrecordable. No abort path may leave a
  row silently `OPEN` with no trace.
- **Broker-call ceiling and ambiguous-placement abort.** `_run()` in
  [`chase.py`](backend/api/algo/chase.py) wraps each broker call in a 30s `asyncio.wait_for`
  ceiling. A `_place_order` timeout takes a dedicated non-retrying ambiguous-abort path, not the
  generic retry, so a timed-out placement cannot become a second live order. A wall-clock stuck
  detector aborts and alerts a chase making no real progress. Its ceiling is always below the
  natural exhaustion budget.
- **Canonical order-truth accessor.** `get_broker_order_truth()` and `apply_order_truth()`
  ([`orders_helpers.py:730`](backend/api/routes/orders_helpers.py#L730),
  [`:762`](backend/api/routes/orders_helpers.py#L762)) are the one way to ask what the broker says
  about an order. They are safe on a missing broker response (never guess a status), row-locked,
  and write the FIFO ledger on a reconciled fill. Chase's in-loop check and its
  post-ambiguous-abort backstop both call them. Every other reconcile path is in the Order-poll
  entry below.
- **ntfy is a binary action-required gate, decided at dispatch.** Every outcome needing operator
  action reaches ntfy as urgent. Fills and other FYI outcomes go to Telegram, email, or log, never
  ntfy. Non-recoverable errors always alert. Recoverable errors still retry, with no alert
  (regression-tested). Alert suppression (market-closed, 10-minute dedup) is bypassed for
  abandonment, exhaustion and stuck alerts, since reconciliation matters regardless of market hours.
- **`AlgoOrder.superseded_broker_order_ids_json`.** New column with a migration. Written at
  cancel-confirm time in `chase.py`, before the replacement is placed
  ([`chase.py:886`](backend/api/algo/chase.py#L886)). The frontend `_supersededBrokerIds` window
  above inferred the same thing from poll timing. This writes it authoritatively, closing the
  duplicate-card race at source.
- **Caller consistency.** Close-position surfaces a FAILED/HELD `ChaseResult` instead of discarding
  it. The ticket path no longer double-alerts on a recoverable error that then succeeds.
- **Countdown status gate.** ChaseCard's countdown and pulse dot were gated on
  `status === 'active'`. `/api/orders/chases/active` never returns that value; it returns only
  `OPEN` and `CANCEL_FAILED`. The countdown showed "—" in production on every surface, while
  Playwright passed because the fixtures mocked the wrong status. The gate is now `OPEN`.
  `CANCEL_FAILED` is excluded on purpose: chase has stopped scheduling re-quotes, and a countdown
  would mislead. The "limit moved" chip's off-by-one is fixed too. `attempts` counts placements
  from 1, not modifications.
- **OrderBook chase-in-flight chip and stale-broker-id Cancel guard.**
  [`OrderBook.svelte`](frontend/src/lib/OrderBook.svelte) and
  [`LogPanel.svelte`](frontend/src/lib/LogPanel.svelte) merged rows so the broker row won over the
  algo row. Broker rows carry no `attempts` / `current_limit` / `next_attempt_at`, so the chip and
  OrderCard's `chase:#N` marker only fired for paper/sim. The merge now copies those fields from
  the algo row. Cancel re-fetches the algo row first, and refuses with a toast and no broker call
  if the `broker_order_id` has changed since the last poll.
- **Header chase drawer, relocated.** The standalone `.chase-chip` is gone. Right-click (desktop)
  or long-press (mobile) on the header Order button opens the chase drawer, via the existing
  `longPress.js` gesture. A normal click still opens a fresh ticket. A plain coloured dot shows
  while a chase is active (no letter, since "C" already means Cash on PositionStrip's pills), with
  a one-time dismissible InfoHint. State lives in the `chaseActiveCount` / `chaseDrawerOpen` stores
  in [`stores.js`](frontend/src/lib/stores.js). `/orders` passes `hideOrder`, since its own
  ChaseCard is always visible.
- **ChaseCard remount-loop fix (`a3ade9db`).** `/orders` mounted two ChaseCard instances as
  mutually exclusive `{#if}`/`{:else}` branches sharing one `bind:activeCount`. Each fresh
  instance wrote its own empty pre-fetch count, which flipped the page's show/hide derivation and
  remounted the other branch, forever. Measured 590-600 req/s against `/chases/active`. Fixed in
  the component, so every consumer is protected: a `_loadedOnce` guard defers the mirror write
  until this instance's first fetch resolves, and the effect's own reads are `untrack()`'d.
- **`/orders` single-instance migration (`23651dd4`).** One always-mounted
  `<ChaseCard headless={!_showChases}>`, matching the header drawer. Section chrome stays mounted
  and toggles with `style:display`, not `{#if}`. There is no empty-state window for the bug class
  to recur in.
- Invariant: a chase never finalizes an order whose broker fate it cannot confirm. A bound value
  written by several component instances must be written only once its writer holds real data.

**Chase Kill lifecycle — algo-order-keyed kill, re-killable CANCEL_FAILED, truthful `ok` (2026-10-23;
commits `fa70a893`, `d53ad4c9`)** — Three linked defects in the Kill path. The Kill route is
`kill_chase` ([`orders.py:1988`](backend/api/routes/orders.py#L1988)).
- **Kill targets the live order, not a snapshot.** The marker is set first, via `mark_order_killed()`
  (see the amendment under "Cancel paths must call chase's mark_killed()" above). If the first cancel
  fails while chase still runs the row, `_rco_kill_resolve_dispatch_race`
  ([`orders.py:1577`](backend/api/routes/orders.py#L1577)) re-reads the row and retries against the
  freshly resolved broker id. If the retry is still ambiguous and chase is active, the response is
  `pending: true` and no status is written. Chase's own terminal write is never stomped.
- **`ok` reflects the real outcome.** The response used to be `ok: true` even on a broker-cancel
  failure or an already-FILLED/REJECTED row. `ok` is now the true outcome. The paper-engine test
  `test_kill_chase_paper.py` pins the new `ok: false` case.
- **CANCEL_FAILED is re-killable.** The gate used to accept only `OPEN`, so a `CANCEL_FAILED` row was
  stuck forever. It now accepts `CANCEL_FAILED` too. A retry first checks broker truth through
  `get_broker_order_truth()`. A row is force-resolved only when two things hold: the broker's error
  text reads as "this order is gone", and the row predates the current trading session. An ambiguous
  failure is never force-resolved. The known AMO variety mismatch is one such ambiguous case.
- **ChaseCard reads `ok` strictly.** `_kill()` in
  [`ChaseCard.svelte`](frontend/src/lib/order/ChaseCard.svelte) treats success as `!!r?.ok && !r?.err`.
  That holds even if the backend regresses to the old shape. A failure fires a sticky toast with the
  real error text, because the in-card banner is cleared by the next 3s poll. `pending: true` fires a
  warning toast, not an error.
- Invariant: a Kill response never reports success for an unconfirmed cancel. A Kill never writes a
  terminal status while a chase still owns the row.
- Deploy coupling: `fa70a893` requires `6ba6936e` (the `mark_order_killed` marker lives in `chase.py`).
  `d53ad4c9` pairs with `fa70a893` (the frontend `ok` contract). Ship them together.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Retry-attach holds its per-row lock across placement AND persist (2026-11-01; commit `85618c6b`)** —
`/retry-template` used to release the per-row template-attach lock the instant
`apply_template_to_order()` returned. The caller then built and committed `attached_gtts_json` with no
lock held. A concurrent fill-triggered attach for the same row (a late postback or chase-terminal fill)
could take the free lock in that gap, read `attached_gtts_json` still NULL, and place a second live
GTT/wing set against the real position. The fix moves the persist inside the lock.
`_rco_run_template_attach()` ([`orders.py:1496`](backend/api/routes/orders.py#L1496)) takes
`_get_template_attach_lock(row.id)` ([`orders_place.py:332`](backend/api/routes/orders_place.py#L332))
once and holds it through the T13 in-lock re-check, the in-lock `filled_quantity` re-read,
`apply_template_to_order()`, `_retry_build_attached_payload()`, `_opp_persist_with_retry()` and, on
exhaustion, `_opp_handle_persist_failure()`. It releases only after all of these.
- A retry-path persist failure now registers the same `_TPL_ATTACH_PERSIST_PENDING` hold
  ([`orders_place.py:329`](backend/api/routes/orders_place.py#L329)) and fires the same alert as the
  fill path. Every other reader of that state therefore treats both paths identically.
- The outcome maps to the response in `_retry_response_for_outcome()`
  ([`orders.py:518`](backend/api/routes/orders.py#L518)). `persist_failed` tells the operator not to
  Re-attach.
- The route calls `_rco_run_template_attach()` only after its own DB session has closed
  ([`orders.py:2379`](backend/api/routes/orders.py#L2379)), so the lock never nests inside that session.
- Test: `backend/tests/test_retry_template_inlock_recheck.py::test_retry_and_fill_triggered_attach_never_place_broker_orders_twice`.
  It uses the real per-row lock registry, not a stub, and proves the fill-triggered attach stays blocked
  until the retry path's persist completes. The commit records that the test was confirmed to fail with
  the lock release restored.

Invariant: a retry-attach and a fill-triggered attach for the same row serialise on one per-row lock.
The attached-GTT record is written before that lock is released, so no second live set can be placed
in between.

**Order reconcile consolidated onto one accessor; periodic order-poll sweep; postback follow-up
verification (2026-10-23; commit `8c0d5180`)** — Three reconcile paths and the open-order watchdog
each carried their own broker-truth logic. The riskiest guessed `UNFILLED` on a missing or empty
broker response. All four now route through `get_broker_order_truth()` / `apply_order_truth()`
(see the round-2 chase entry above): `list_active_chases`, the admin bulk and per-card
`/algo/reconcile` routes in `backend/api/routes/orders.py`, and `background.py`'s watchdog.
- **The accessor is deliberately thin.** It omits side effects. The new
  [`order_poll.py`](backend/api/algo/order_poll.py#L60) `reconcile_row_and_followup()` adds them
  back: template attach, ws-resubscribe, and an `order_correction` alert on a genuine correction.
  The correction alert is urgent ntfy (action-required). It renders through
  `format_notification_header()` with the corrected row's own `agent_id`, so it leads with origin.
- **Chase-active no-op guard.** `reconcile_row_and_followup()` is a full no-op while
  `is_chase_active()` ([`chase.py:722`](backend/api/algo/chase.py#L722)) is true. The hazard it
  prevents: a background corrector racing a routine, still-in-flight chase fill sees the broker
  fill before chase records it, and fires a false `order_correction` on every normal fill. The
  chase owns that row until it finishes.
  - *Amended 2026-10-23 (commit `64810434`, O5):* the no-op is no longer absolute.
    `reconcile_row_and_followup()` ([`order_poll.py:66`](backend/api/algo/order_poll.py#L66)) takes an
    `owning_chase=True` kwarg, which skips the `is_chase_active` gate for exactly one caller: chase's
    own periodic broker-truth check, `_ch_periodic_broker_truth_check`
    ([`chase.py:3046`](backend/api/algo/chase.py#L3046)). That check runs while the marker is set, so
    without the bypass the migration would be a permanent no-op. It passes `fire_alert=False`, so a
    routine self-resolving chase fill does not raise an `order_correction` alert. The backstop reconcile
    `_ch_backstop_reconcile_one` ([`chase.py:824`](backend/api/algo/chase.py#L824)) needs no bypass,
    because it runs after the marker is cleared.
- **Periodic sweep.** `_task_order_poll()` ([`order_poll.py:258`](backend/api/algo/order_poll.py#L258))
  covers every live `OPEN` / `CANCEL_FAILED` order broker-wide, independent of chase. Cadence is the
  existing 5-minute book-poll backstop (`performance.refresh_interval`, same YAML fallback chain).
- **Postback follow-up.** After every terminal postback event, `orders_postback.py` schedules
  `_pb_followup_verify` 5 seconds later
  ([`_pb_schedule_followup_verify`](backend/api/routes/orders_postback.py#L940)). It is
  non-blocking, so the webhook response is not slowed, and it catches a wrong or incomplete
  payload.
- **Admin HTTP contract changed.** Two behaviours that a frontend or operator doc may still assume
  the old way:
  - Admin bulk reconcile's `missing` field used to mean "broker confirmed gone, marked UNFILLED".
    It now means "broker response unavailable, row left untouched".
  - Per-card reconcile no longer returns HTTP 502 on a broker fetch failure. It returns
    `truth.available=False` with an explanatory `note`. Safer, but a hard error became a soft one.
- **Accepted tradeoff.** A prior-day abandoned `OPEN` row no longer auto-resolves to `UNFILLED`,
  because the watchdog's day-scoped broker snapshot cannot see it. The impact is UI and DB noise
  only. `recover_live_chases()` in `background.py` re-verifies each order with a targeted lookup
  (Kite's `order_history(order_id)`, not the day-scoped bulk list) before resuming a chase, and
  skips the restart if it cannot confirm. A dead row therefore cannot be resurrected into a live
  order.

**Chase correctness — restart safety and circuit-breaker scope (2026-10-23; commits `ceddd178`,
`d6632590`; O2 and O5 are amended into the entries above)** —
- **Restart recovery never trusts a failed cancel (`ceddd178`).**
  `_recover_query_and_cancel_resting` ([`background.py:8012`](backend/api/background.py#L8012)) used to
  swallow a `cancel_order` exception at WARNING and return the post-cancel read. If that read showed the
  order still resting, `recover_live_chases()` ([`background.py:8193`](backend/api/background.py#L8193))
  restarted chase with the full remaining quantity, on top of the live original. Now, when the cancel
  call itself raised, the status must be re-verified as gone (`_CH_CONFIRMED_GONE_STATUSES`). If it
  cannot be, that restart is skipped for this cycle and an alert fires for manual review. This is the
  same fail-closed shape as chase's own ambiguous-cancel abort. A cancel that returns normally is
  unaffected. This extends the "Accepted tradeoff" note in the order-reconcile entry above: restart
  now also refuses on an ambiguous cancel, not only on a failed lookup.
- **A confirm-window timeout is not a broker rejection (`d6632590`).** The 15s ticket-confirm
  `asyncio.wait_for` can expire while `_ch_seed_pre_fill_net_qty` fetches positions across all accounts.
  The order may still land and be handled by the abandonment path. `_start_live_chase` now raises
  `ChaseConfirmTimeout` ([`orders_helpers.py:294`](backend/api/routes/orders_helpers.py#L294), a
  `RuntimeError` subclass) only on that timeout. `_ticket_handle_live_place_error` skips
  `_record_rejection` and `_maybe_send_breaker_alert` for this type alone. A genuine broker rejection
  still counts toward the breaker.
- Invariant: restart and abort paths never guess broker fate. The circuit breaker counts only real
  rejections.

**Live ticket placement fail-closed on AlgoOrder pre-persist (2026-09-28, commit 8fca413b)** — Ticket placement (`orders_place.py:ticket_order_handler`) used to silently ignore DB insert failures when pre-persisting the `AlgoOrder` row, swallowing exceptions and proceeding to place a live order completely untracked. Root-caused via live prod incident: `AlgoOrder #1088` was placed live, chased for ~12 minutes, never appeared in operator views, and was never reconciled post-session. Fix: any DB insert failure (constraint violation, transaction rollback, timeout) now returns `HTTPException(503 SERVICE_UNAVAILABLE)` immediately, refusing the order and rolling back to client. Client sees a clear failure and can retry; no untracked live orders escape.

**OrderBook no longer flickers on transient broker-fetch failure (2026-09-28, commit 298cd38c)** — Order display grid (`OrderBook.svelte`) was falling through to algo-only stale data (a 5-min-old cache) on any transient broker fetch failure (network timeout, 429, DNS), causing rows to flicker cancelled/filled back to OPEN and breaking operator visibility. Related to "Staleness indicator freeze rule" — this is a sibling consumer. Fix: froze to last-known-good broker state on failure, showing the last fetch's result (empty if never fetched) instead of silently collapsing to local-only stale cache.

**Multi-leg basket submit must not close the SymbolPanel modal mid-placement (2026-10-16)** — `SymbolPanel.svelte:submitBasket()` calls the host's `onSubmit` prop once PER PLACED LEG (same payload shape as a single-order submit), by design — SymbolPanel itself never closes on submit ("modal stays open after a successful chain submit so they can place more legs without re-opening"). Every host honors this except `MarketPulse.svelte`, whose `onSubmit={() => closeTicket()}` closed unconditionally on the very first callback — so a multi-leg Chain basket placed from MarketPulse vanished after leg 1 even though every leg genuinely placed. `derivatives/+page.svelte` and `orders/+page.svelte` already use a non-closing pattern (toast/refresh only); MarketPulse now matches — `onSubmit` shows a brief `toast.success(...)` instead of calling `closeTicket()` (which remains wired to the × button / `onClose` only). Invariant: a `SymbolPanel` host's `onSubmit` must never assume "called once" — basket submits call it N times, and closing on the first call truncates the UI mid-placement even when every leg succeeds.

**Qty +/- stepper on a staged basket pill removes the leg at zero (2026-11-18, commit `46353a1d`)** —
The Chain tab's strike +/- (`_netAgainstBasket`,
[`OptionChainTab.svelte:618`](frontend/src/lib/order/OptionChainTab.svelte#L618)) already removed a
leg that reached qty 0. The generic pill stepper shown under the chain for any staged leg
([`SymbolPanel.svelte:2644-2645`](frontend/src/lib/SymbolPanel.svelte#L2644)) instead floored at 1 and
disabled itself. Fix: decrementing to 0 now calls `removeBasketLeg(i)`, the same function the ×
button calls ([:2708](frontend/src/lib/SymbolPanel.svelte#L2708)), instead of clamping. Invariant: a
route that reduces a staged leg to zero removes it. No staged leg sits at qty 0 with its minus
disabled.

**Order-ticket "Market closed" false warning on MCX CE/PE cache miss (2026-10-23; commit
`20b3b71a`)** — Live report: a GOLD CE ticket showed "Market closed — order will queue" while MCX
was open. The 2026-10-22 root-future rescue in `exchangeOptions`
([`OrderTicket.svelte`](frontend/src/lib/order/OrderTicket.svelte)) covered only `kind === 'FUT'`. A
resolved CE/PE whose exact row missed the instruments cache fell through to the generic
`['NFO','BFO']` list, which has no MCX entry. The rescue now also covers CE/PE, in both
`exchangeOptions` and `_resolvedExchange`: extract the root by regex, then `findNearestFuture`. The
two draft-promotion callers (MarketPulse `_openTicketFromDraftRow`, derivatives `executeDraft`) try
the same rescue before the hardcoded NFO hint. `executeDraft` also never awaited the instruments
cache, a real cold-cache race. This was a misleading warning, not a silent placement failure. The
backend segment gate checks the real segment independently and was never blocked.

**Order submission gated on market depth; chase classifies recoverable vs non-recoverable failures (2026-10, commit daee65d2)** — Every template/ticket places only LIMIT or GTT orders (no MARKET), so submission needs the active strike's own bid/ask at least once before a price can be meaningful. `OrderTicket.svelte`'s `_lastQuote` (set via `onDepthQuote`) was never reset on a strike change, so switching strikes left a PREVIOUS strike's stale quote satisfying the "depth has loaded" check — an operator who clicked Submit the instant a new strike opened could reach the server and get a late, confusing "limit price required" rejection instead of a disabled button. Fix: `_lastQuote` resets to `null` on every resolved-symbol change (same effect that already resets `_lots`/`_lotsTouched`); a new `_depthPending` derived (`showLimit && !_lastQuote`) gates `submit()` (explicit early return before the broker call), OrderTicket's own footer Submit button (excluded for `_draftMode`, which never calls the broker), and — piped through the existing `onTicketStateChange` mirror — SymbolPanel's shared common-action Submit button (`_ticketDepthPending`) and its `_modalFireSubmit()` click handler.

Separately, `backend/api/algo/chase.py` now classifies order failures as recoverable or not instead of only special-casing `BrokerInputError`. `_ch_is_recoverable_error()` treats `BrokerInputError`/`BrokerCapabilityError`/`BrokerAuthError` as non-recoverable (abort the chase immediately, same as `BrokerInputError` always did); everything else — `BrokerRateLimitError`, `BrokerNetworkError`, and any untyped exception — retries (still capped by `_MAX_CHASE_ERRORS = 3`) with a fresh depth-derived price on the next attempt, since chase always recomputes price from live depth every iteration anyway. `BrokerRateLimitError` gets a longer backoff (`_CH_RATE_LIMIT_BACKOFF_SECONDS = 30`) than the normal re-quote interval so a burst of retries doesn't re-trip the same broker cooldown. A broker `REJECTED` poll status (previously ALWAYS terminal, no retry) is now re-examined by `_ch_rejection_is_recoverable()`: a price-shaped reason (`"price"`, `"circuit"`, `"tick"`, `"range"`, `"stale"`, `"band"`) returns a new `"rejected_continue"` signal that `_ch_handle_poll_signal()` treats exactly like the existing `"cancelled_continue"` signal — back off `cfg.rejection_backoff_seconds`, reset `current_order_id`, and let the loop reprice and retry — completing a design the `ChaseConfig.rejection_backoff_seconds` docstring already described but the code never wired up for REJECTED. **Operator instruction, explicit and non-negotiable: margin/RMS/risk/permission rejections are NEVER recoverable**, even if the same message also mentions price (e.g. "margin shortfall for this price range") — `_ch_rejection_is_recoverable()` checks `_CH_NON_RECOVERABLE_REJECTION_HINTS = ("margin", "rms", "risk", "permission", "blocked")` FIRST and returns `False` immediately on a match, before ever consulting the price-hint list.

**Frontend SWR extension — Orders grid, LogPanel tabs and Derivatives strategy/spot survive reload (2026-11-19; commit `1784d373`)** — Extends stale-while-revalidate to surfaces that blanked on tab switch or reload. Three mechanisms, each chosen by fetch shape.
- **`ordersStore` (`md.orders`).** New `createDataStore` singleton ([marketDataStores.svelte.js:639](frontend/src/lib/data/marketDataStores.svelte.js#L639)). It is the first consumer outside the original eight broker-data domains. `OrderBook.svelte`'s merge logic (broker and algo dedup, chase supersede tracking, session-boundary filter) moved into the store's fetcher. The fetcher now THROWS on a genuine broker-leg failure, replacing a `Promise.allSettled` that swallowed it. `createDataStore`'s keep-last-good path therefore owns the freeze, not a second hand-rolled one.
- **`_loading` derivation.** `$derived(ordersStore.loading)` is wrong: it flips true on every ~5s poll tick. The real gate is `value == null && !error && !meta.fetchFailed` ([OrderBook.svelte:122](frontend/src/lib/OrderBook.svelte#L122)). It means "no data yet", not "a fetch is in flight right now".
- **LogPanel tabs (`orderRows`/`orderEvents`/`gttRows`, `agentLog`, `alertsLog`).** A lighter mechanism: direct `cachedRead`/`cachedWrite` pairs from [persistentCache.js](frontend/src/lib/data/persistentCache.js), keyed per `mode` or `simScope`. Not full `createDataStore`, because those fetchers are not key-stable across mode and scope and do not throw. The mode-switch wipe effect ([LogPanel.svelte:276-287](frontend/src/lib/LogPanel.svelte#L276)) needed a `_hydratedForMode` one-shot guard ([:394](frontend/src/lib/LogPanel.svelte#L394)). On the hydrated mode's first run it skips ONLY the stale-rows clear, not its routing branches.
- **Derivatives `strategy` cache.** Swapped from raw `sessionStorage` to `cachedRead`/`cachedWrite` ([derivatives/+page.svelte:4681-4741](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L4681>)). Payload shape, TTL, generation guard and per-underlying `_strategyStale` isolation are unchanged. Behavioural change: the cache now survives full reload and tab close, and its scope moves from per-tab to shared across tabs. Two open derivatives tabs share one cached snapshot.
- **`underlyingSpotStore` Tier-2.** Per-root persistence ([underlyingSpotStore.svelte.js:45](frontend/src/lib/data/underlyingSpotStore.svelte.js#L45)). Hydration must NOT happen inside `getUnderlyingSpot()`. That function is read inside `$derived.by(...)` blocks (e.g. `portfolioStore.svelte.js`). `untrack()` only suppresses dependency tracking. It does not make a `$state` write safe during a derived's evaluation, so the write throws `state_unsafe_mutation`. See "Reactive safety" under Key Patterns ([CLAUDE.md:394](CLAUDE.md#L394)). Hydration lives in `loadUnderlyingSpots()` ([:108](frontend/src/lib/data/underlyingSpotStore.svelte.js#L108)), which always runs from an onMount or `$effect`.
- Invariant: a store read from inside a `$derived` stays a pure read. Tier-2 hydration, or any other `$state` write, belongs in the effect or onMount that calls it, never inside the read function.

**Frontend request-generation guard against out-of-order fetches (2026-09-28, commit aae9fd03)** — `createDataStore` in `frontend/src/lib/data/dataStore.svelte.js` now carries a generation/request-ID on every fetch and discards responses from older generations. A slower older fetch could previously clobber a faster newer one's result, leaving stale data displayed as current. Invariant: response consumer always rejects any payload with gen_id < current_gen_id before applying to store state.

**MCX virtual-root alias no longer flips between calendar-spread legs (2026-09-28, commit d49d003d)** — `_add_mcx_spot_anchors`'s Pass 2 (`backend/api/background.py`, pure-futures positions with no CE/PE) aliased whatever specific-expiry symbol was already held, not necessarily the front-month contract. `_virtual_root_aliases` (`kite_ticker.py`) is keyed by TOKEN, not root, so holding both legs of a calendar spread on the same root (e.g. `CRUDEOIL26OCTFUT` + `CRUDEOIL26NOVFUT` both held at once) registered TWO tokens under the one virtual-root symbol "CRUDEOIL" — whichever leg ticked most recently silently won the shared slot any SSE/`getSnapshot("CRUDEOIL")` consumer reads. Fix: Pass 2 now resolves the SAME canonical front-month contract Pass 1 uses (`list_active_futures(root, limit=1)`) for these roots too, deduplicated per root, instead of aliasing whichever expiry happens to be held. Invariant: any virtual root resolves to exactly one active contract token at any given time, for both options-anchored and pure-futures-only roots.

**NAV forced write now scoped to genuine gaps (2026-09-28, amends existing entry)** — The "NAV write-skip / force-write policy" entry already documents the skip-on-understated behavior. Amending: `_run_nav_compute_once` (`backend/api/background.py:7075`) now passes a pinned `target_date` to `write_nav_snapshot()` instead of letting the function recompute "today" AFTER its own potentially-slow `compute_firm_nav()` call. If NAV compute straddles IST midnight, the write could land on the wrong calendar date and break date-based query filters. By pinning the date at entry, the write goes to the intended date regardless of compute duration.

**Alert-latch hydration query now bounded to today at SQL level (2026-09-28, amends existing entry)** — The "Alert evaluation and latching" entry's "Deploy-survival hydration" paragraph already documents hydration from today's `agent_events` rows. Amending: the database query bound is now enforced at the SQL level (`_v2_hydrate_latch()` in `backend/api/algo/agent_engine.py:2170`) instead of pulling full history and filtering in Python. On process restart, this bounds the hydration cost to one day's data instead of scanning the entire `agent_events` table, important for long-running production instances with years of historical events.

**Position state badge system (2026-10-16, commit 09ec8c6f; manual pin feature REMOVED
2026-10-17, commits d760f352 + 2467151c)** — The manual "Pair with…"/"Unpin" feature is gone
per operator decision: `PositionPinPicker.svelte`, the `POST`/`DELETE /api/positions/pin`
routes, `PositionRow.pin_group_key`, and `SymbolContextMenu.svelte`'s pair entry were removed.
`_migrate_drop_position_pairs_table` (`backend/api/database.py`) drops the `position_pairs`
table idempotently. Historical record only; do not reintroduce a manual pin without a new
design decision. The auto-pair display system (`pair_group_key`, `is_orphan`,
`_auto_pair_positions()`) is unaffected.

`frontend/src/lib/data/positionStateBadge.js:positionStateBadge(row)` remains the SSOT for
the St-column badge on both MarketPulse's Positions grid and the derivatives Legs grid.
Priority order is auto-paired > orphan (two states — the former GTT branch was removed 2026-11,
Track 3, T3.4; see the function's own docstring). The derivatives Legs grid's data pipeline
(`frontend/src/lib/data/expiryPnl.js:buildPositionRowFromBroker()`) passes `has_gtt`,
`pair_group_key`, and `is_orphan` through; it previously stripped them via an explicit field
whitelist, which was the root cause of the grid always showing a decorative orphan glyph.
`pairGroupSort.js` keys on `pair_group_key` only (via `${account}|${pair_group_key}`).
Invariant, still in force for chase: it does not consult `pair_group_key` for any execution
decision. (The "bracket armature" and `template_attach.py` clauses of this invariant are moot —
both were removed in the later Bracket/Template/GTT removal, T3.1–T3.4, 2026-11; historical record
only.) The two auto-pairing algorithms
(`_auto_pair_positions` quantity-waterfall vs. `_classify_mcx_group` CE/PE-net) disagree in
principle, and reconciling them is a separate decision. `AlgoOrder.parent_order_id` (set by
take-profit, template/wing attach, and chase; no longer settable from the UI) remains the only
order-level pairing signal execution paths read.

**Draft positions — long-press selection, OrderBook/LogPanel relabel, per-underlying payoff toggle (2026-10-21; prior round `6bf3dfd7`)** — `6bf3dfd7` made draft positions behave as real positions everywhere except margin, chase, bracket, and close, and deleted the single global `showDraftInPayoff` payoff toggle. This round changes three surfaces. Spec: [PULSE_SPEC.md](docs/specs/PULSE_SPEC.md) §4.4.1.
- **Selection for bulk clear.** The per-row checkbox is gone from the MarketPulse Positions grid and the derivatives Legs grid. Long-press (touch) or right-click (desktop) on a draft row enters selection mode for that grid and selects the row. Real (non-draft) rows keep their existing context menu. The header `Clear Selected Drafts (N)` button renders only while N > 0. A Cancel (✕) button beside it exits selection without deleting. Gesture reuses the `longPress.js` contextmenu+touch pair; the Legs grid row-level handler carries an 800 ms de-dupe guard in `_startDraftSelection` ([`derivatives/+page.svelte`](frontend/src/routes/(algo)/admin/derivatives/+page.svelte)). **Superseded 2026-10-22 (commit `85a275cd`):** the gesture on a draft row now opens the unified menu instead of selecting directly — see the amendment below.
- **Relabel, not hide, in OrderBook and LogPanel.** A draft `AlgoOrder` row (`mode='draft'`, `status='OPEN'`) stays in the merged list with a `DRAFT` pill (`.mode-pill-draft`) in place of its status badge, and is excluded from every status-chip count. Hiding was rejected because an operator could lose track of a draft. Showing it as OPEN was rejected because it risks mistaking it for a resting broker order, which is worse. The predicate is `isDraftOrderRow()` in [`draftOrderRow.js`](frontend/src/lib/data/draftOrderRow.js), shared by both panels so they cannot drift. Chase visibility needed no change: `list_active_chases` excludes `mode='draft'`, and the chase chip requires `attempts > 0`.
- **Per-underlying payoff toggle (`DRAFT ON` / `DRAFT OFF`).** Shown only when the viewed underlying has a draft leg. State is a `SvelteMap` keyed by `selectedUnderlying.toUpperCase()`, defaults ON, and is session-only. The 6bf3dfd7 global toggle was deleted because its exclusion was scattered as `!showDraft &&` across ~8 aggregate sites, and each new aggregate risked skipping it. This version differs in two ways. It is per-underlying, because Snapshot and EV render rows for underlyings other than the charted one, so one global boolean would either leak into or blank those rows. And it is gated in one place: `_isLegEnabled` calls `isDraftLegIncluded()` ([`derivativesMath.js`](frontend/src/lib/data/derivativesMath.js)), so every aggregate that already reads enabled-state inherits it. The button key reuses the page's existing `toUpperCase()` underlying canonicalisation, not a fresh root helper, so MCX virtual-root aliasing cannot make button visibility and the gate disagree.
- Invariant: a draft row is never counted in an order-status chip. The payoff toggle narrows only `source === 'draft'` legs, and only through `_isLegEnabled`. It never hides the Legs or Positions grid row, so Clear stays reachable regardless of toggle state.

**Draft sweep at market open, and draft gestures moved into the unified context menu (2026-10-22; commits `e8ca302b`, `85a275cd`)** — two amendments to the round above.
- **Sweep (`e8ca302b`).** A draft that survives to the next trading-day 08:00 IST boundary after its creation is auto-cleared. `_sweep_stale_drafts()` in [background.py](backend/api/background.py) selects `AlgoOrder` rows with `mode='draft'`, `status='OPEN'`, and `created_at < settlement_cutoff_for("NON-MCX")`. It deletes each through `orders.py:_draft_delete_by_id`, the same guard the manual Clear button uses. The tick `_ds_tick_draft_sweep` runs once per day at or after 08:00 IST and is marked done before the sweep starts, so a mid-sweep failure is not retried every 30s. Drafts created after today's boundary survive until the next day's boundary. The gate is calendar-only (`_draft_sweep_is_trading_day` → `is_trading_day()`), not `exchange_clock.get_nse_open_time()`. That function falls back to 08:00 on a plain weekend, which would have swept Friday's drafts on Saturday. When N > 0, one info-tier Telegram line reports the count. No new UI.
- **Gesture (`85a275cd`).** The round-2 diversion is superseded. Long-press and right-click on any row, draft rows included, open the unified [SymbolContextMenu.svelte](frontend/src/lib/SymbolContextMenu.svelte). "Select for clear" and "Promote to real" are draft-only items inside that menu. "Select for clear" is the only path into selection mode. MarketPulse's hand-rolled menu is gone, and all six of its buckets use the shared component. The touch long-press timer and `pointercancel` handling are unchanged. Only the action taken on the gesture changed. The header Clear and Cancel controls described above are unchanged.
- Invariant: a draft row's gesture opens the one unified menu, like every other row. Selection for clear is reached only through that menu's item, never through a bare gesture.

**Auto-pairing is CE/PE-aware, and the Positions grid is per-account (2026-10-17, commit
8a59a17e, amends existing entry)** — The lot-waterfall grouping key in
`_auto_pair_positions()` (`backend/api/routes/positions.py`) and in `splitPairedLots()`
(`frontend/src/lib/data/lotPairSplit.js`) is now `(account, root_symbol, option_type)`, with
`option_type` ∈ CE / PE / None. A CE leg can never waterfall-match a PE leg of the same root,
account, and quantity, so a short PE no longer falsely pairs with a long CE. `option_type` comes
from a digit-anchored suffix regex (`_option_type()` backend, `_optTypeFallback()` frontend), not
a plain `endswith('CE')`, so equity tickers that happen to end in "CE" or "PE" (RELIANCE,
BAJFINANCE) are never misread as options. Futures and equity rows carry `option_type = None` and
group as before. Grid side: MarketPulse's Positions grid now keys every row by `(account, symbol)`
(`mergePositionRows()` in `frontend/src/lib/data/pulseUnified.js`), not only lot-split pieces, so
a symbol held in two accounts shows one row per account. The symbol-subtotal row that
`buildPositionsDisplayRows()` injected above multi-account symbols (`_isSubtotal`,
`.mp-subtotal-row`) was REMOVED 2026-10-17 (commit 2467151c, per operator: "the aggregate
rows in positions should be removed"). Spec:
[PULSE_SPEC.md](docs/specs/PULSE_SPEC.md) §14 "Per-account rows".

**Underlying-block-order preservation in grid sort composition (2026-10-17, commits
929a772c, 2bd4b3dc)** — MarketPulse's Positions grid and PerformancePage's Positions grid
both apply a two-layer sort composition: underlying-block grouping (options CE/PE cluster
with their underlying root), then intra-block account-and-pair ordering. Two separate bugs
corrupted the block order when an account-scoped sort ran. (1) MarketPulse
(`_pairGroupPostSort`): the function called a bare `pairGroupSort(params.nodes)` BEFORE
the block-anchor computation, discarding the upstream underlying-block structure; the sort
result fed into `postSortGroups2Level()`, which tried to re-anchor blocks but read corrupted
data. Fix: compose underlying-block preservation with account-then-pair ordering applied ONLY
WITHIN each block. Also fixed `pairGroupSort.js`'s orphan branch to be account-scoped: before,
a bare global key clumped every account's orphans together at the very end; now each
account's orphans sort to the end of that account's own cluster. (2) PerformancePage
(`frontend/src/routes/(algo)/admin/perf/+page.svelte`): the existing `pairGroupSort(params.nodes);
postSortGroups2Level(params)` sequence also ran the pair sort before the block anchor
computation. Fix: drop the `pairGroupSort` call entirely — `postSortGroups2Level`'s own sort
fully overwrites intra-block order anyway, making the earlier pass redundant and harmful.
Invariant: never let an account/pair sort run before a block-anchor computation reads the
result — composition order is critical to preserve cross-option grouping.

**Hand-rolled-grid column sort SSOT — `columnSort.js`/`columnSort.svelte.js` (2026-11)** —
Every ag-Grid-based grid already had column sort for free (`sortable: true` on
`defaultColDef`, `sortingOrder: ['asc','desc',null]`). `algoGridUtils.js` now exports
`SORT_CYCLE`/`DEFAULT_COL_DEF` as the one shared constant pair both `mkBaseGridOpts()` and
`pulseGridSetup.js`'s `PULSE_DEFAULT_COL_DEF`/`PULSE_SORTING_ORDER` (now plain re-exports)
derive from. The derivatives Legs/Candidates grid (`.cand-grid`, a hand-rolled CSS-subgrid
table, not ag-Grid) had none. `frontend/src/lib/data/columnSort.js` (pure core:
`cycleSortState`, `applyColumnSort`) + `columnSort.svelte.js` (thin `$state`-backed
`createColumnSort()` wrapper) is the SSOT any **future** hand-rolled grid should reuse
instead of building a bespoke sort mechanism — operator: "this functionality is ssot".
`cycleSortState` advances the identical 3-state cycle (`SORT_CYCLE`) ag-Grid's own
`sortingOrder` uses, so a hand-rolled grid's click behaviour matches the Pulse grids
mechanically, not just visually. `applyColumnSort` returns the rows array UNCHANGED (same
reference) when no sort is active, so callers skip evaluating a live-tick accessor
(LTP/P&L/etc.) on the default render path; its null-handling mirrors ag-Grid's own
nulls-as-minimum comparator (nulls sort first on asc, last on desc), with a stable
original-index tiebreak.
- **Composition-order invariant (the risk this plan's own analysis flagged, see the
  "Underlying-block-order preservation" entry above for two prior live incidents of the same
  class).** The derivatives grid's `displayedCandidates` already composed a pair-group sort
  (`sortRowsByPairGroup`, clusters auto-paired CE/PE legs with their underlying) before a
  drafts-last reshuffle. The column-sort feature slots in at the SAME structural point rather
  than restructuring the pipeline: stamp a stable `_ord` index on every row (replaces the
  `{#each}` key's loop-index fallback, since an active column sort re-orders rows on every
  live tick and the loop index would otherwise remount rows mid-sort) → when no column is
  actively sorted, `sortRowsByPairGroup(rows)` runs over EVERY row including drafts, exactly
  as before column sort existed → when a column IS actively sorted, `applyColumnSort` replaces
  that call at the identical point → the drafts-last `filter`/`concat` reshuffle runs
  UNCONDITIONALLY afterward either way, so drafts never leave the bottom regardless of sort
  state. This composition lives in `frontend/src/lib/data/candidateRowComposition.js`
  (`composeDisplayedCandidates`), pulled out of `+page.svelte`'s own `$derived.by` specifically
  so a regression test can assert the null-sort path is BYTE-IDENTICAL to the literal
  pre-column-sort two-liner, not a hand-mirrored copy.
- **Accessor/cell agreement.** `CandidateLegRow.svelte`'s inline leg-display `$derived`s
  (`isClosed`/`ltp`/`cost`/`displayQty`/`_chgPct`, plus the Lots column's proxy-beta-scaling
  branch) were extracted verbatim into `derivativesMath.js` (`legIsClosed`/`legLiveLtp`/
  `legChgPct`/`legDisplayQty`/`legCost`) and `lotsForRow.js` (`legLotsValue`) so the 18
  sortable columns' accessors (`CAND_COLUMN_SPECS` in `+page.svelte`) read the EXACT same
  functions the rendered cells do — a column sort can never disagree with what's on screen.
  `legLiveLtp`/`legLotsValue` take the live tick / proxy-row as PARAMETERS rather than
  importing `symbolStore.svelte.js`/`hedgeProxies.js` themselves: both of those modules
  transitively import rune-using `.svelte.js` files, which this project's Vitest toolchain
  (no Svelte compiler plugin) cannot evaluate — importing either transitively from
  `derivativesMath.js`/`lotsForRow.js` would break every test importing them (`nav.js`,
  `portfolioStore.svelte.js`, `pageLoad.js`, …). Callers (`CandidateLegRow.svelte`,
  `+page.svelte` — both already import `liveSnap`/`getProxyRow`) resolve the live value
  themselves and pass it in, keeping every extracted function genuinely pure.
- Checkbox / St / EV stay unsortable (EV is a hardcoded `'—'` placeholder with no real
  per-leg data to sort). Exp Close tab header clicks are inert — its own band/theta ordering
  would be corrupted by a column sort, same reasoning as the pair-group block risk above.
Invariant: an account/pair-group sort composition's "no explicit sort" path must stay
byte-identical to its pre-column-sort behaviour; a new explicit sort mode only ever REPLACES
the default clustering call at the same structural point, never wraps or reorders around it.

**Derivatives Legs view is a three-mode dropdown; the new default Legs view groups by account only
(2026-11-18, commit `efe3dd67`)** — The two-option `<AlgoTabs>` (Legs / Exp Close) on the derivatives
page was replaced by the existing `$lib/Select.svelte` dropdown, with three modes:
- **Legs** (new default, `legsTab === 'legs'`): grouped by account and sorted within each account. No
  CE/PE pairing. This mirrors the MarketPulse Positions grid convention.
- **Paired**: the old "Legs" CE/PE auto-paired behaviour, relabelled.
- **Exp Close**: unchanged.

The Legs grouping is `sortRowsByAccountOnly()`
([`pairGroupSort.js:199`](frontend/src/lib/data/pairGroupSort.js#L199)). It is selected inside
`composeDisplayedCandidates()`
([`candidateRowComposition.js:49`](frontend/src/lib/data/candidateRowComposition.js#L49)), which now
takes a three-mode `{ mode }` contract. Same commit: a confirmed regression in the underlying-anchor
row guard, which would have hidden the anchor on the Paired view. The guard now tests
`legsTab === 'expiry'`, not `legsTab !== 'legs'`. Invariant: each mode's no-explicit-sort path is a
pure grouping choice. An active column sort still overrides it at the same structural point, as in
the hand-rolled grid entry above.

**Derivatives Legs grid — St column removed on the unpaired Legs view; Greeks and Risk cards rebuilt
as CSS grids (2026-11-18, commit `403eb694`)** — Two independent changes in one commit, both on the
derivatives page.
- **St (pairing-state) column is removed from layout on `legsTab === 'legs'`.** It shows pairing
  state, so it only means something on Paired and Exp Close. The unpaired Legs view is where it is
  meaningless. Each row type guards its own St cell with `{#if legsTab !== 'legs'}`:
  - header cell: [`+page.svelte:5731`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L5731>)
  - underlying-anchor cell: [`+page.svelte:5924`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L5924>)
  - TOTAL-row filler span: [`+page.svelte:6077`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L6077>)
  - per-leg cell: [`CandidateLegRow.svelte:378`](<frontend/src/routes/(algo)/admin/derivatives/CandidateLegRow.svelte#L378>)
- **Subgrid lockstep constraint.** `.cand-grid` is a fixed-track CSS grid, one track per column. Every
  row type (header, anchor, leg row, TOTAL) must emit exactly one DOM child per track.
  `class:cand-grid-no-state={legsTab === 'legs'}` ([`+page.svelte:5690`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L5690>))
  selects `.cand-grid.cand-grid-no-state` ([`+page.svelte:7945`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L7945>)),
  the same track list minus the 28px St track. Removing or adding a column means editing all four row
  types and both track lists together. A Playwright track-count assertion in
  `derivatives_legs_paired_expclose_dropdown.spec.js` guards the pairing.
- **Greeks and Risk are grids, not wrapped `.kv-pair` lists.** Greeks
  ([`+page.svelte:6365`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L6365>)) has 10 flat
  children: 5 header labels, then 5 values. `.opt-kv-greeks`
  ([`+page.svelte:7105`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L7105>)) uses
  `repeat(5, minmax(max-content, 1fr))` and `overflow-x: auto` for narrow viewports, so no Greek is
  clipped. Risk ([`+page.svelte:6418`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L6418>))
  has no header row. `.opt-kv-risk`
  ([`+page.svelte:7170`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L7170>)) is a
  two-column `max-content minmax(max-content, 1fr)` grid, and each `.kv-pair` is `display: contents`
  ([`+page.svelte:7199`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L7199>)). Both keep
  `flex: 1; align-content: center`, so the content stays vertically centred in its card.
- Invariant: a `.cand-grid` row-type template must emit exactly one DOM child per grid track. Adding or
  removing a column, such as St, requires updating every row type's markup and its matching
  `grid-template-columns` block in lockstep. A guard added to one row type alone silently mis-aligns the
  grid.

**Derivatives Legs dropdown narrowed; Greeks header decoration; Risk & EV goes responsive with its
own header row (2026-11-19, uncommitted this session)** — Three follow-ups to the 2026-11-18 entry above, all on
the derivatives page.
- **Legs view-picker narrowed ~30%.** `.cand-view-select` (the Legs / Paired / Exp Close dropdown in
  [`+page.svelte`](<frontend/src/routes/(algo)/admin/derivatives/+page.svelte>)) changed from
  `flex: 0 1 11rem; min-width: 6.5rem;` to `flex: 0 1 7.7rem; min-width: 4.5rem;`. No markup change.
- **Greeks header and value cells take the grid-header decoration.** The header row (Δ Γ Θ 𝒱 ρ) and the
  value row of `.opt-kv-greeks` now use the same `--grid-header-*` tokens that `.cand-headrow` and
  `.byund-headrow` already use: a background band and amber bottom border on headers, a faint bottom
  border on values. Before this, these cells shrink-wrapped with `inline-flex` and had no header
  decoration. The rules are scoped to `.opt-kv-greeks .kv-k-greek` and `.opt-kv-greeks .kv-v` only. The
  shared base `.kv-k-greek` and `.kv-v` rules are deliberately untouched, because Risk & EV reuses them.
- **Risk & EV is a responsive, header-bearing grid.** It was a single column, one metric per row, with no
  header row, per the 2026-11-18 design. The layout is now:
  - Default and mobile floor: 4 tracks, two metric|value pairs per row.
  - `@media (min-width: 1180px)`: 6 tracks, three pairs per row. This reuses the breakpoint the file
    already uses for the Payoff and Legs two-up row, not a new magic number.
  - A 6-span `Metric | Value | Metric | Value | Metric | Value` header row was added. Its 5th and 6th
    cells are hidden below 1180px and shown above it, using `nth-child` plus the same media query.
  - Why this shape: a flex-pair or `repeat(auto-fit, …)` redesign was rejected. The grid keeps its
    `minmax(max-content, 1fr)` overflow safety, so a long value such as three breakevens forces the grid
    to scroll and is never silently ellipsis-clipped. The header cell count also stays deterministic,
    not computed at runtime.
  - `.kv-pair { display: contents; }` and the existing `.opt-kv-risk .kv-v` vertical-centring rules are
    unchanged. The six `.kv-pair` divs have no markup change.
- **Mid-task design reversal.** The Risk & EV card was first scoped as deliberately header-less, matching
  the 2026-11-18 original. The operator then said it "can have a header too". That request produced the
  design in the bullet above.
- **Specs rewritten to match.**
  - `frontend/e2e/derivatives_greeks_risk_restructure.spec.js`: static CSS and shape assertions, plus a
    live test across two viewport tiers.
  - `frontend/e2e/alignment_overflow_audit.spec.js`: its strict two-column `.opt-kv-risk` assertion is now
    the 4/6-track responsive shape.
- Invariant: the Risk & EV header's visible cell count and the grid's actual track count are driven by the
  identical `@media (min-width: 1180px)` query, so they can never disagree.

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

## Future direction

**Future multi-market extensibility (operator note, 2026-11-25, no timeline, applies to new work
only)** — This codebase may eventually extend to US markets (equity, options, commodities). When
writing NEW code, prefer parameterized timezone/market-hours/holiday-calendar handling over
hardcoded IST/NSE/MCX literals where it costs little to do so (e.g. pass a timezone/exchange-
calendar identifier through rather than assuming IST, reuse this codebase's existing calendar-gate
abstractions — `exchange_schedule`, `market_special_sessions`, `_segment_is_open()` — rather than a
new IST-only check). This does NOT mean retrofitting existing IST-specific code, and does NOT mean
building US-market support now — it's a preference to apply when touching new code, nothing more.

**Kite Console P&L, tradebook and ledger backfill — Playwright over the web Console, not an API
(2026-11-26/27; commits not verified)** — Zerodha's Kite Connect API has no historical trade or P&L
report. `orders()`, `order_history()` and `trades()` take no date range, and the client has no
report method. So [scripts/kite_console_pnl_sync.py](scripts/kite_console_pnl_sync.py) drives the
human Kite Console web UI with Playwright, for one offline report pull. It must never place orders.
The script runs standalone, outside `ramboq_api` and `ramboq_conn`, and is cron-driven. The
operator manages the schedule; the script installs none. The module docstring is the reference for
selector status and residuals.
- **Why it exists.** The operator wants to mine trading history for patterns. The sanctioned API
  cannot supply the historical trade record, so the Console web report is the only source.
- **Modes.** `--mode backfill` pulls equity, derivatives and commodities from `_BACKFILL_START`
  ([kite_console_pnl_sync.py:233](scripts/kite_console_pnl_sync.py#L233)). The code value is
  2026-04-01. The module docstring's 2026-03-01 is stale. `--mode sync` pulls derivatives and
  commodities only. It scrapes only on the first trading day on or after an MCX or NFO expiry that
  is not yet synced ([`should_sync_today()`, :1785](scripts/kite_console_pnl_sync.py#L1785)). The
  "synced through" marker is `task_markers.kite_console_pnl_sync_last_expiry_date`
  ([:246](scripts/kite_console_pnl_sync.py#L246)). A missed run is caught up later, not skipped.
- **CLI.** `--account` (repeatable), `--segment` (repeatable: `equity`, `derivatives`,
  `commodities`), `--ledger-only` and `--dry-run`
  ([:2792-2834](scripts/kite_console_pnl_sync.py#L2792)). `--segment` gives each segment a fresh
  browser. One long browser session degraded late in a full multi-month run. `--ledger-only` gives
  the Funds Statement its own invocation, so segment runs do not re-scrape it each time.
- **Chunking.** `chunk_by_calendar_month()` ([:1832](scripts/kite_console_pnl_sync.py#L1832)) splits
  each range by calendar month. `resolve_sync_plan()` ([:1884](scripts/kite_console_pnl_sync.py#L1884))
  widens the sync window to span two expiry cycles (`_SYNC_RANGE_LOOKBACK_DAYS = 70`,
  [:241](scripts/kite_console_pnl_sync.py#L241)). When no previous expiry is resolvable it falls back
  to a 35-day start bound ([:245](scripts/kite_console_pnl_sync.py#L245)).
- **Dedup.** `ingest_rows()` ([:1547](scripts/kite_console_pnl_sync.py#L1547)) upserts
  `ON CONFLICT (account, report_type, dedup_key)`. Tradebook rows key on the broker's `trade_id`,
  which is stable across overlapping pulls. P&L rows key on (symbol, expiry, requested range). Two
  pull ranges therefore land as two rows and are never merged into a wrong aggregate.
  `build_dedup_key()` is at [:1423](scripts/kite_console_pnl_sync.py#L1423).
- **Cooloff isolation.** `KiteConsoleConnection` ([:855](scripts/kite_console_pnl_sync.py#L855))
  overrides two hooks. `init_kite_conn()` is the browser login, and `_login_cooloff_path()` points
  at the script's own file, `/tmp/ramboq_kite_console_login_cooloff.json`
  ([:292](scripts/kite_console_pnl_sync.py#L292)). It never touches the live REST path's
  `_KITE_LOGIN_COOLOFF_PATH`, so a failed Console login cannot block the live account, and the
  reverse holds too. The escalating backoff and the in-memory streak are reused unchanged from
  `connections.py`. Only login-step failures (`ConsoleLoginError`,
  [:299](scripts/kite_console_pnl_sync.py#L299)) arm the cooloff. Post-login scraping failures
  (`ConsoleStructuralError`, [:321](scripts/kite_console_pnl_sync.py#L321)) never do, so a broken
  selector cannot lock the account out. The cooloff-independence decision was made 2026-11-26. It
  reverses an earlier, deliberate shared-file design.
- **Known residuals, flagged and not fixed (per the module docstring).** `sync_account()` holds the
  live path's cross-process login lock for the whole browser login. That can outlast the lock's 30s
  timeout, and a concurrent live REST re-login for the same account would then raise
  `BrokerNetworkError`. The console object also loads the live path's cached token on construction.
  That is inert today, but would be harmful if a future caller used the token.
- **Credentials from the DB.** `load_active_kite_accounts()` ([:977](scripts/kite_console_pnl_sync.py#L977))
  reads `broker_accounts`. `build_console_secrets_blob()` ([:1001](scripts/kite_console_pnl_sync.py#L1001))
  decrypts the same columns `Connections._build_kite_conn()` reads. `secrets.yaml` is never the
  account-credential source, so a stale file value cannot arm the cooloff.
- **Masking.** The full active roster is registered, so the mask matches the live `Z1####` form. The
  downloaded file name is built from the masked account, never from Kite's suggested name, which
  embeds the raw code ([:845](scripts/kite_console_pnl_sync.py#L845)). The diagnostics directory
  is mode 0700, because a raw DOM dump cannot be scrubbed the way a log line can
  ([:341-369](scripts/kite_console_pnl_sync.py#L341)).
- **Alerts from a short-lived process.** A standalone script never starts `log_store.run_forever()`,
  so a bare `logger.critical()` would be lost on exit. `alert_critical()`
  ([:1046](scripts/kite_console_pnl_sync.py#L1046)) logs one tagged CRITICAL record. It then runs one
  real flush and dispatch cycle through `_flush_and_dispatch_once()`
  ([:1026](scripts/kite_console_pnl_sync.py#L1026)). No alert logic is duplicated.
- **Reconciliation.** `reconcile_against_daily_book()` ([:2627](scripts/kite_console_pnl_sync.py#L2627))
  compares the synced P&L with `daily_book` through `compare_pnl_groups()`
  ([:2505](scripts/kite_console_pnl_sync.py#L2505)). A disagreement goes to
  `alert_pnl_reconciliation_disagreement()` ([:2752](scripts/kite_console_pnl_sync.py#L2752)). It
  routes to the `pnl-reconciliation-alert` agent ([event_agents.py:2889](backend/api/algo/event_agents.py#L2889)),
  which is an FYI on `telegram_info`, not action-required.
- **Selectors.** The module header still says the selectors are unverified placeholders. That is
  stale. The 2026-11-26/27 live runs verified and corrected them. Each fix is recorded in the
  docstrings of `verify_logged_in()` and `navigate_to_reports()`
  ([:475-641](scripts/kite_console_pnl_sync.py#L475)).
- **Storage.** Rows land in `KiteConsolePnlSync` ([models.py:2637](backend/api/models.py#L2637)).
  The `broker` column defaults to `kite` at the DDL level
  ([models.py:2777](backend/api/models.py#L2777)). Raw CSV and XLSX downloads are kept under
  `data/kite_console_downloads/` ([:231](scripts/kite_console_pnl_sync.py#L231)) as the audit source,
  and are never deleted.
- Invariant: a Console scrape never changes the live trading account's login state. The masked
  account is the only account identity written to disk, to logs, or into an alert.

**Dhan historical trade and ledger backfill — the REST SDK, not a browser (2026-11-27; commits not
verified)** — [scripts/dhan_pnl_sync.py](scripts/dhan_pnl_sync.py) mirrors the Kite Console backfill's
architecture. It uses the same mode and CLI shape, writes the same table, and imports the same
shared helpers rather than copying them. It differs in one important way: it calls Dhan's real REST
endpoints, not a browser.
- **Why no browser.** The `dhanhq` v2 SDK exposes `Statement.get_trade_history(from_date, to_date,
  page_number)`, which is paginated, and `Statement.ledger_report(from_date, to_date)`. Both were
  confirmed by introspecting the installed SDK ([dhan_pnl_sync.py:7-12](scripts/dhan_pnl_sync.py#L7)).
- **Shared token, by design.** Unlike Kite Console, Dhan's historical endpoints use the SAME REST
  access token as live trading. A second, independent `DhanConnection` here would invalidate
  conn_service's live token, because Dhan allows one active token per source IP. It would also arm
  the shared on-disk login cooloff on a failed script login. The script therefore never builds its
  own connection. It calls `Connections().rebuild_from_db()` once, then resolves accounts through
  `backend.brokers.registry.get_broker()` ([dhan_pnl_sync.py:14-39](scripts/dhan_pnl_sync.py#L14)).
  `history.py:backfill_funds` uses the same accessor.
- **Adapter methods.** `DhanBroker.funds_ledger()` ([dhan.py:1007](backend/brokers/adapters/dhan.py#L1007)),
  `ledger_entries_raw()` ([:1037](backend/brokers/adapters/dhan.py#L1037)) and `trade_history()`
  ([:1092](backend/brokers/adapters/dhan.py#L1092)). `ledger_entries_raw()` is a separate method
  rather than a `funds_ledger(raw=True)` flag, because `funds_ledger()` already has a shipped caller.
- **SDK-name fix (commit `198277260`, not verified).** The SDK method was once called
  `get_ledger_report`. The real name is `ledger_report`. Both `funds_ledger()` and
  `ledger_entries_raw()` now use it ([dhan.py:1013-1020](backend/brokers/adapters/dhan.py#L1013),
  [:1073](backend/brokers/adapters/dhan.py#L1073)).
- **Deploy coupling.** These methods live in `backend/brokers/`. They take effect only on a prod
  deploy that sets `CONN_TOUCHED`. Against a stale conn_service, every account fails with "has no
  method 'trade_history'". That is a clean `BrokerError`, not a silent no-op
  ([dhan_pnl_sync.py:41-51](scripts/dhan_pnl_sync.py#L41)).
- **Scope.** Only `tradebook` and `ledger` rows are written. Dhan has no P&L-statement endpoint, so
  `report_type='pnl'` is never produced. Deriving P&L by FIFO from tradebook rows is out of scope.
- **Unverified against a live account.** No Dhan credentials were available when this was built.
  The client-id key name is unverified, so several spellings are scrubbed by `_dhan_scrub_client_id()`
  before anything reaches `raw_row` ([dhan_pnl_sync.py:61-67](scripts/dhan_pnl_sync.py#L61)).
- **Known defect, cross-referenced, not repeated here.** The backfill has an MCX lot-size defect.
  When a security's lot size is not cached, `_normalise_trades()` falls back to a raw quantity that
  may be in lots, not contracts. It logs only a WARNING ([dhan_pnl_sync.py:476-488](scripts/dhan_pnl_sync.py#L476)).
  The warm-up call there lowers the risk without removing it. The fix is in a parallel work stream
  and has no CLAUDE.md entry yet. Read that entry when it lands.
- Invariant: a Dhan backfill never opens a second session against the live Dhan token. Its rows
  carry `broker='dhan'` in the shared table.

**History API and MCP tools — historical order, trade, funds and Console P&L surfaces
(2026-11-26/27; commits not verified)** — [backend/api/routes/history.py](backend/api/routes/history.py)
exposes read routes under `/api/admin/history/`, all gated by `view_audit`:
`/orders` ([:882](backend/api/routes/history.py#L882)), `/trades` ([:935](backend/api/routes/history.py#L935)),
`/funds` ([:988](backend/api/routes/history.py#L988)), `/realized-pnl` ([:1053](backend/api/routes/history.py#L1053)),
`/tradebook` ([:1108](backend/api/routes/history.py#L1108)), `/ledger` ([:1178](backend/api/routes/history.py#L1178)),
and `/pnl-summary` ([:1234](backend/api/routes/history.py#L1234)).
- **Two different things share each name.** `/trades` is the `daily_book` settlement snapshot, not
  the Console tradebook. `/funds` is the `daily_book` cash snapshot, not the Console ledger. The
  Console data is `/tradebook` and `/ledger` ([history.py:28-34](backend/api/routes/history.py#L28)).
- **Source of each route.** `/tradebook` and `/ledger` query `kite_console_pnl_sync` directly.
  `/realized-pnl` and `/pnl-summary` go through `get_accumulated_pnl()`
  ([kite_console_pnl_sync.py:2351](scripts/kite_console_pnl_sync.py#L2351)). `/pnl-summary` is a
  win/loss aggregate meant as a first pass at pattern analysis. It does no backtesting.
- **`broker` filter.** `/tradebook` and `/ledger` use `getattr()`, so the filter engages once the
  column exists. `/realized-pnl` and `/pnl-summary` accept `kite` or no value. Any other value
  returns an empty result until `get_accumulated_pnl()` gains a `broker` kwarg
  ([history.py:39-50](backend/api/routes/history.py#L39)).
- **MCP tools.** Seven read tools are added in [kite_server.py](backend/mcp/kite_server.py):
  `get_order_history` ([:955](backend/mcp/kite_server.py#L955)), `get_trade_history`
  ([:1007](backend/mcp/kite_server.py#L1007)), `get_funds_history` ([:1049](backend/mcp/kite_server.py#L1049)),
  `get_realized_pnl_history` ([:1083](backend/mcp/kite_server.py#L1083)),
  `get_historical_tradebook` ([:1136](backend/mcp/kite_server.py#L1136)),
  `get_historical_ledger` ([:1198](backend/mcp/kite_server.py#L1198)) and
  `get_pnl_summary` ([:1253](backend/mcp/kite_server.py#L1253)). None needs a confirm token. The
  server now registers 34 `@app.tool()` functions in total.
- **Reconciliation is pushed, not pulled.** A genuine disagreement reaches the operator through the
  alert pipeline (`pnl-reconciliation-alert`, [event_agents.py:2889](backend/api/algo/event_agents.py#L2889),
  `SEED_VERSION` 13). These endpoints never report it.
- Invariant: the GET routes never write. Every row a route returns is already in an audited table.

**`hedge_pct` — auto-staged hedge leg, DSL param and Chain-tab Hedge checkbox (2026-11, Part A;
commits not verified)** — A hedge leg is a second, further-OTM, opposite-side option on the same
underlying, expiry and option type as the parent. It is sized to cost roughly `hedge_pct`% of the
parent's premium. It is neither the deleted Bracket wing nor Part C's MCX netting. Do not unify the
three ([hedge_strike.py:12-20](backend/api/algo/hedge_strike.py#L12)).
- **DSL.** `hedge_pct` is an optional number on the `place_order` token
  ([agent_grammar.yaml:1207](backend/config/grammars/agent_grammar.yaml#L1207)) and on the `order`
  token ([:1307](backend/config/grammars/agent_grammar.yaml#L1307)). It applies only to NFO options
  and is ignored otherwise.
- **Server.** `_action_place_order()` ([actions_live.py:1015](backend/api/algo/actions_live.py#L1015))
  reads `params.hedge_pct` at [:1177](backend/api/algo/actions_live.py#L1177) and
  [:1209](backend/api/algo/actions_live.py#L1209). The helpers are
  `_al_hedge_precheck_symbol()` ([:359](backend/api/algo/actions_live.py#L359)),
  `_al_hedge_close_guard()` ([:427](backend/api/algo/actions_live.py#L427)),
  `_al_hedge_precheck_and_guard()` ([:487](backend/api/algo/actions_live.py#L487)),
  `_al_resolve_hedge_plan()` ([:639](backend/api/algo/actions_live.py#L639)),
  `_al_prepare_hedge_leg()` ([:711](backend/api/algo/actions_live.py#L711)),
  `_al_resolve_and_prepare_hedge()` ([:777](backend/api/algo/actions_live.py#L777)),
  `_al_handle_hedge_chase_outcome()` ([:888](backend/api/algo/actions_live.py#L888)) and
  `_al_detect_hedge_pairing_issue()` ([:927](backend/api/algo/actions_live.py#L927)). The
  2026-11-28 ordering and timeout changes are in the amendment below.
- **Strike search.** `resolve_hedge_strike()` in [hedge_strike.py](backend/api/algo/hedge_strike.py)
  accepts a candidate inside a ±50% band around the target. `_TOLERANCE_FRACTION` is at
  [:44](backend/api/algo/hedge_strike.py#L44). A target of 50 accepts a real cost ratio in 25–75.
- **Never blocks the parent.** A close, a non-option symbol or no candidate inside tolerance each
  skip the hedge silently ([agent_grammar.yaml:1204-1206](backend/config/grammars/agent_grammar.yaml#L1204)).
  The one exception is a post-dispatch exception, which now alerts (see the amendment below).
- **Chain tab.** The Hedge checkbox ([OptionChainTab.svelte:1563](frontend/src/lib/order/OptionChainTab.svelte#L1563))
  defaults to 50% for a BUY parent and 25% for a SELL parent ([:135-136](frontend/src/lib/order/OptionChainTab.svelte#L135)).
  Staging happens in `_maybeStageHedgeLeg()` ([:873](frontend/src/lib/order/OptionChainTab.svelte#L873)).
  The staged leg carries `_hedgeParentKey` and `_hedgeParentSig` ([:921-922](frontend/src/lib/order/OptionChainTab.svelte#L921)).
  It is never a merge or netting target ([:708](frontend/src/lib/order/OptionChainTab.svelte#L708),
  [:735](frontend/src/lib/order/OptionChainTab.svelte#L735)). It is re-synced or removed when its
  parent changes ([:977-1006](frontend/src/lib/order/OptionChainTab.svelte#L977)).
- **Duplicated on purpose.** The Python `hedge_strike.py` and the JS `resolveHedgeStrike()`
  ([spreadGate.js:165](frontend/src/lib/data/spreadGate.js#L165)) implement the same rules without
  sharing code. Each docstring says it mirrors the other
  ([hedge_strike.py:4-10](backend/api/algo/hedge_strike.py#L4)).
- **Console DSL gap.** The Console parser under `frontend/src` does not reference `hedge_pct`. A
  saved agent can carry it through the backend catalog only. The EBNF spec now records this
  ([AGENTS_GRAMMAR_EBNF.md](docs/specs/AGENTS_GRAMMAR_EBNF.md), "Actions").
- Invariant: a hedge is never staged for a close, never blocks its parent, and never merges into a
  manually staged leg.
- **Amended 2026-11-28 — close-guard ordering, its timeout, and its alert (commits `f9708b2f9`,
  `ecd2ac906`). Extends the "a hedge is never staged for a close" invariant above.**
  - **The original bug.** The 2026-11-27 reorder created `parent_task` before the whole hedge
    resolution, including the position read in `_al_hedge_close_guard()`
    ([actions_live.py:427](backend/api/algo/actions_live.py#L427)). A fast close fill could then
    flatten the account before that read. The guard misread "flat" as "nothing to close" and staged a
    hedge on a closing order.
  - **The split.** `_al_hedge_precheck_and_guard()` ([:487](backend/api/algo/actions_live.py#L487))
    runs the cheap symbol precheck and the close guard. It finishes before `parent_task` is created
    ([:1190](backend/api/algo/actions_live.py#L1190)), and is called at
    [:1176-1178](backend/api/algo/actions_live.py#L1176). `_al_resolve_and_prepare_hedge()`
    ([:777](backend/api/algo/actions_live.py#L777)) runs the slow quote fetch, strike search and hedge
    preflight/persist after dispatch, concurrently with the parent. The perf goal of the 2026-11-27
    change is kept.
  - **Timeout.** The guard await is wrapped in `asyncio.wait_for` with `_AL_HEDGE_GUARD_TIMEOUT_S = 8`
    ([:484](backend/api/algo/actions_live.py#L484), [:535-538](backend/api/algo/actions_live.py#L535)).
    On timeout it fails safe to "no hedge" ([:542-550](backend/api/algo/actions_live.py#L542)).
    It is 8s, not the 30s of `_CH_BROKER_CALL_TIMEOUT_S`
    ([chase.py:1186](backend/api/algo/chase.py#L1186)). That 30s bounds a chase loop already running.
    Here a hang would park the parent's own dispatch, so the value must stay well under the 12s
    option-chain quote timeout the slow half tolerates. The precedent is `_BROKER_ORDERS_TIMEOUT = 8`
    ([orders_helpers.py:604](backend/api/routes/orders_helpers.py#L604)). The module constant is read
    at call time so tests can patch it.
  - **Post-dispatch exception now alerts (`ecd2ac906`).** `_al_resolve_and_prepare_hedge()`'s broad
    except used to log a WARNING with `self_alerted=True` and fire nothing. It now calls
    `_al_hedge_prepare_failure_alert()` ([:683](backend/api/algo/actions_live.py#L683), call at
    [:855-858](backend/api/algo/actions_live.py#L855)), as the other hedge-skip paths already do.
  - **Known residual, not fixed.** Two paths still skip the hedge with only a WARNING and no alert:
    the guard timeout branch ([:542-550](backend/api/algo/actions_live.py#L542)) and the guard's
    generic `except Exception` ([:551-557](backend/api/algo/actions_live.py#L551)). The parent proceeds
    unhedged. Left for an operator decision, as it is low-stakes.
  - Tests: `backend/tests/test_hedge_leg_actions.py`. The timeout case is around
    [:1525-1545](backend/tests/test_hedge_leg_actions.py#L1525). The call-order case is documented at
    [:1230-1260](backend/tests/test_hedge_leg_actions.py#L1230).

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

**Expiry-devolvement daily_book backfill — one mechanism, five fixes in one session (2026-11-28;
commits `a14ea8037`, `b83be7dee`, `7f47e4349`; the original build commit is not verified)** — An MCX
option that devolves into a future at settlement can have that future's first `daily_book` row land
at the broker after the main EOD snapshot has already run. A delayed pass backfills the gap.
- **Schedule.** `_ds_tick_expiry_devolve_backfill()` ([background.py:4456](backend/api/background.py#L4456))
  fires once per session, about 30 min after the MCX close. Its one-per-session marker is DB-backed
  (`task_markers.expiry_devolve_backfill_date`, [background.py:4424](backend/api/background.py#L4424)),
  so a restart inside the window does not re-run it.
- **Candidates and gap diff.** `_edb_query_mcx_positions_rows()`
  ([daily_snapshot.py:1744](backend/api/algo/daily_snapshot.py#L1744)) and `_edb_mcx_expiring_accounts()`
  ([:1942](backend/api/algo/daily_snapshot.py#L1942)) are pure DB reads. No broker call is made unless an
  account holds an MCX option expiring that session. Candidacy does not filter on ltp, because a
  null-ltp row still proves the holding. The gap is `missing_rows = [... not in existing]` at
  [:2047](backend/api/algo/daily_snapshot.py#L2047), after the broker fetch at [:2040](backend/api/algo/daily_snapshot.py#L2040).
- **Fix 1 — reuse the EOD batch stamp (`a14ea8037`).** Backfilled rows reuse the account's own EOD
  `captured_at` from `_edb_existing_captured_at_for_account()`
  ([:1881](backend/api/algo/daily_snapshot.py#L1881)), passed to `_upsert_rows(..., captured_at=...)` at
  [:2071](backend/api/algo/daily_snapshot.py#L2071). A fresh `now()` would make the backfilled row the
  exclusive "latest batch". The closed-hours reader in `positions.py` would then show only that row and
  drop the account's other positions. With no existing batch the write is skipped, with a WARNING
  ([:2063-2070](backend/api/algo/daily_snapshot.py#L2063)).
- **Fix 2 — session-anchored tick (`a14ea8037`).** The session date is resolved first
  ([background.py:4507-4508](backend/api/background.py#L4507)). Gate rows come from
  `_effective_gate_rows_for_date("MCX", session_day)` ([:4512](backend/api/background.py#L4512)), not
  today-anchored `_effective_gate_rows("MCX")`. A Friday session's +30 min crosses into Saturday, and the
  Mon–Fri filter returned no rows, so the backfill silently never fired after a Friday MCX session. Same
  midnight-wrap class as the `exchange_clock.py` entry above.
- **Fix 3 — the stamp helper reads valid batches only (`b83be7dee`).**
  `_edb_existing_captured_at_for_account()` adds `ltp IS NOT NULL AND ltp > 0`
  ([:1935-1936](backend/api/algo/daily_snapshot.py#L1935)). Without it, a mid-session null-out batch (see
  the 2026-11-26 `market_lifecycle.py` entry) could supply the stamp. That is the same masking corruption
  as fix 1, by another path. The filter matches the readers' own `latest_batch` filter.
- **Fix 4 — gap detection matches what readers deliver (`7f47e4349`).**
  `_edb_existing_symbols_for_account()` ([:1766](backend/api/algo/daily_snapshot.py#L1766)) treats a
  symbol as "existing" only when BOTH hold:
  1. Batch membership: the row's `captured_at` equals the account's max valid-batch stamp (subquery at
     [:1858-1868](backend/api/algo/daily_snapshot.py#L1858)).
  2. Per-row delivery: `ltp IS NULL OR ltp > 0` ([:1875](backend/api/algo/daily_snapshot.py#L1875)). A
     null-ltp row is shown. A zero-ltp row is dropped by the reader.
  Two simpler shapes were rejected in review ([:1799-1829](backend/api/algo/daily_snapshot.py#L1799)). A
  per-row-only filter would flag a mixed-exchange sibling's legitimate null-out as missing, causing a
  spurious backfill. A batch-only filter counts a zero-ltp row as existing, so a bad row is never
  backfilled.
- **Alert.** Any backfilled write logs at ERROR ([:2088-2095](backend/api/algo/daily_snapshot.py#L2088)).
  That reaches `ERROR_AGENT` as action-required.
- **Known residual, not fixed.** A flat (qty=0) row with `ltp=0` fails criterion 2, so it reads as
  missing. It is then rewritten through the inherited `_upsert_rows` writer design, which this change
  does not alter. That can still trigger the ERROR at [:2088](backend/api/algo/daily_snapshot.py#L2088).
  Narrow in practice; flagged by audit.
- Invariant: a backfilled row carries the account's own EOD stamp. A symbol counts as captured only when
  the readers would deliver it.

**Expiry auto-close never reached the broker — an exchange-gate context mismatch (fixed) and a
string-vs-date expiry comparison (open) — 2026-11-27** — Live incident:
`expiry-day-mcx-itm-auto-close` skipped three cycles on the night of a real MCX GOLD26NOV expiry
with `exchange closed: MCX`, while MCX was genuinely open. Two independent defects sit on that path.
Only the first is fixed. Expiry auto-close is therefore NOT yet functional end to end.
- **Fixed: the exchange gate read keys that were never set.** `_exchange_gate_passes()`
  ([actions.py:135](backend/api/algo/actions.py#L135)) read flat `nse_open`/`mcx_open` keys off the
  top-level `run_cycle` context. `run_cycle` stores the real flags only under
  `context["segment_flags"]`. A missing key reads as closed, so every action with a real exchange
  target was blocked. The gate now prefers `segment_flags` and falls back to the flat dict for a
  hand-built context ([actions.py:163-188](backend/api/algo/actions.py#L163)). The root-cause note
  sits at [agent_engine.py:918-930](backend/api/algo/agent_engine.py#L918). The commit is not
  verified in this pass.
- **Open: `expiry.py` compares a string to a date.** `OptionPosition.expiry` is declared `date`
  ([expiry.py:122](backend/api/algo/expiry.py#L122)). The position builder assigns it from
  `inst.get("expiry")` ([expiry.py:566](backend/api/algo/expiry.py#L566)). In conn-service mode that
  value arrives as a JSON string, not a `date`. The filter `p.expiry == today`
  ([expiry.py:833](backend/api/algo/expiry.py#L833)) is therefore always False, and
  `scan_positions()` finds zero expiring positions. The mechanism and the 2026-11-26/27 prod-log
  confirmation are as reported by the 6D documentation audit. They were not re-checked here.
  **Status: a fix is in progress in a parallel work stream and has not landed.** Do not describe
  expiry auto-close as working until that fix ships and is confirmed live.

**Auto-close a short option at 90% of premium captured — one real agent, staged through a generic
hold/release/auto-release mechanism, 4 sprints (2026-11-08; commits `5583e869`, `4aea966a`,
`e7563522`, `6c426e1a`, `d17a93be`, `bd0d2a9f`, `2421034e`, `a57ab68e` for this sprint's own
`_ae_build_agent_row`/`_ae_sync_existing_builtin` fix and the `exit-tp-short-option-90` seed, both
in `agent_engine.py`)** — Flow: a short option position captures 90% of its premium →
`short_option_gain_from_entry_pct >= 90` matches → `close_position` fires → because the agent carries
`require_release=True`, `_dispatch_live_action` (`actions.py`) intercepts it BEFORE the real broker
handler and stages a HELD `AlgoOrder` (`HoldCategory.AGENT_CLOSE`) instead, with an action-required
alert. The hold auto-releases after `release_timeout_minutes` (5) unless the operator cancels it from
Held Orders first; release re-verifies the live position before resuming the chase.
- **Sprint 1** (`5583e869`) — `positions.any_symbol`, a true per-row fan-out scope (distinct from
  `positions.any_underlying`'s per-underlying aggregate and `positions.worst_symbol`'s single-row
  collapse); `gain_from_entry_pct`; `_latch_key` gained a `tradingsymbol` dimension (alongside
  account/underlying, not a fallback) so two different legs in one account never share a latch.
  **Confirmed blocking finding, left unfixed by design**: `agent_evaluator._eval_all`'s cross-row join
  over a fan-out scope recognises only `'acct'`/`'und'` join keys — an `all[]` of two separate leaves
  (`qty < 0` AND `gain >= 90`) over `positions.any_symbol` wrongly carries a leg through on ACCOUNT
  alone, even when that leg only satisfied one leaf. `TestSpikeAAndCrossJoinBlindSpot`
  (`test_sprint1_autoclose_foundation.py`) pins the actual (buggy) behaviour as a documented, confirmed
  gap — fixing `_eval_all` itself was explicitly out of scope (shared engine code, wider blast radius).
- **Sprint 2** (`4aea966a`) — a non-blocking try-lock inside `chase_order()` itself, keyed on
  `(account, exchange, symbol)`. It had to live there, not at either call site: Sprint 1's Spike B
  proved `_action_live_close_position` and `release_held_order`/`_chase_released` are two fully
  independent code paths with zero shared code before `chase_order()`. Released as soon as the first order is
  placed+synced, not held across the multi-minute cancel-and-replace retry loop — a genuinely later,
  non-concurrent close for the same key is never blocked by this lock.
- **Sprint 3** — `short_option_gain_from_entry_pct` (`e7563522`) avoids Sprint 1's cross-join gap
  entirely: it folds the `qty < 0` direction check and the digit-anchored CE/PE instrument-type check
  INSIDE itself, so the eventual agent's whole condition is a SINGLE leaf, never an `all[]`. Generic
  hold infra (`6c426e1a`, `d17a93be`): `HoldCategory.AGENT_CLOSE` falls through to the default release
  handler; `hold_record()` snapshots `auto_release_at` at stage time (a later edit to
  `release_timeout_minutes` can never retroactively move an already-staged deadline); `Agent.
  require_release`/`release_timeout_minutes` are deliberately absent from `update_agent`'s PUT
  allow-list and `_AI_REFINE_WRITABLE_FIELDS` — only agent-creation time or a direct DB/admin action
  can set them. The hold check itself (`bd0d2a9f`): `_dispatch_live_action` intercepts `close_position`
  for any `agent.require_release is True` agent (checked `is True`, never bare truthiness — a
  MagicMock test double auto-vivifies a truthy non-`True` attribute), BEFORE resolving the real broker
  handler, reached only on the live branch (mirrors the privilege boundary of the `trade_mode` fix
  below). Operator-cancel suppression: `_al_agent_close_recently_cancelled_this_session` discriminates
  a cancelled-but-never-placed hold via `status == 'CANCELLED' AND broker_order_id == ''` (not a
  `hold_json` category read — cancel clears `hold_json`) matched against `(agent_id, account, symbol,
  exchange, side)`, scoped to the current trading session (`expiry_freeze.session_date_of`); any
  lookup failure fails TOWARD staging, never toward silent suppression. The auto-release scan
  (`2421034e`, `background.py:_task_agent_close_auto_release`) dispatches through the real
  `get_release_handler("agent_close")` → `release_held_order` — no new release logic, no new lock;
  that function's own `.with_for_update()` + `status != "HELD"` guard already makes a concurrent
  manual-release-vs-scan race resolve safely. **Kill switch is `agent.status != 'inactive'`, NOT a
  literal `== 'active'` check** — a persistent agent moves to `'cooldown'` immediately after every fire
  (`_cycle_compute_post_fire_status`), so a literal active-only check would make auto-release
  essentially never fire for this exact agent shape; `'cooldown'` and `'completed'` are ordinary
  engine-driven states and must not block a release the agent already decided to make.
- **Sprint 4 (this entry) seeds the one real agent, `exit-tp-short-option-90`.** Three gaps found and
  fixed before seeding, all in `agent_engine.py`:
  - **`_ae_build_agent_row` never read `require_release`/`release_timeout_minutes` from a spec at
    all** — the exact bug class the 2026-10-31 `expiry-day-itm-auto-close` incident was (that one was
    `trade_mode`), but worse here: combined with `trade_mode: "live"`, a `close_position` action would
    have reached the real broker immediately, with no staged hold and no operator review — the entire
    point of this agent silently defeated. Fixed with the same `if "key" in agent_def:` passthrough
    pattern already used for `trade_mode`.
  - **`_ae_sync_existing_builtin` restart-sync for `require_release` is ONE-DIRECTIONAL** — mirrors the
    "Ships INACTIVE" status pattern: False → True only, via the extracted `_ae_sync_require_release_
    fail_safe`, never True → False. The model column's own docstring documents that an admin may
    deliberately flip this OFF via a direct DB action; restart must never silently undo that.
  - **Agent-level cooldown blocks evaluation of every leg, not just the firing one** — confirmed by
    reading `_cycle_in_cooldown`/`_ae_cycle_eval_and_buffer`: a persistent agent's status moves to
    `'cooldown'` after ANY fire, and `_ae_cycle_eval_and_buffer` returns BEFORE buffering a new fire
    while `_cycle_in_cooldown(agent)` is true — that gate is AGENT-LEVEL, not per-leaf. A non-zero
    `cooldown_minutes` here would have silently blocked a SECOND, different short leg from ever being
    evaluated while the agent was still cooling down from the FIRST leg's fire. Fixed by seeding
    `cooldown_minutes: 0` — `_cycle_in_cooldown`'s `elapsed < agent.cooldown_minutes` is then always
    False. Per-leg dedup still applies independently: `_v2_apply_escalation_gate` falls back to
    `cfg['cooldown_min']` (`alerts.cooldown_minutes`, default 30) whenever `agent.cooldown_minutes` is
    falsy (`0 or cfg[...]`), and the hold-staging path's own dedup (`_al_find_held_agent_close`,
    cancel-suppression) covers the rest.
  - **`trade_mode: "live"` is set explicitly** — triple-checked, the single highest-leverage line in
    this whole plan, confirmed via a real `_resolve_mode()` call forced onto the main branch with the
    paper kill-switch off.
  - **The "Ships INACTIVE" guard (`_ae_guard_seed_status`) does not catch this agent** — it triggers
    only on the literal phrase "Ships INACTIVE" appearing in a seed's own `description`; this agent's
    description does not contain it, confirmed by driving the real guard function against the real spec.
  - **The rich-alert enrichment is additive, not a replacement** — `_v2_exit_tp_short_option_enrichment`
    is appended to the generic kind/threshold table (never replacing it — that table carries the leg's
    real gain% against the 90% threshold), slug-gated the same way `expiry-day-preclose-alert`'s own
    enrichment is. Its deadline/cancel text is DELIBERATELY CONDITIONAL ("if staged...") — this agent's
    own alert fires on every breach, before it can know whether the hold-staging path actually staged
    anything (staging can be suppressed by an earlier cancel, an already-HELD row, or a failed
    verification) — a concrete "auto-releases at HH:MM" claim would be a lie in those cases. Sibling
    legs on the same underlying are listed via the identical grouping key (`row.get('underlying')`)
    `scope_positions_any_underlying` uses, masked once. One real fire therefore produces TWO alerts:
    this agent's own medium-tier rich alert, and the hold's separate, pre-existing `action_required=True`
    urgent alert (`_al_send_agent_close_hold_alert`, Sprint 3, left unmodified) — accepted by design.
  - **`$row` binding is a genuine first** — `test_agent_action_fanout.py`'s own regression test
    previously asserted NO builtin agent uses `{"$row": ...}`; this agent is the one documented
    exception (scoped by slug, not loosened blanket), because its fan-out condition matches a different
    leg per fire and `close_position` must bind that leg's own `account_id`/`symbol`/`exchange`
    (`resolve_row_ref_params`, actions.py — Sprint 16's pre-existing bare-NAME mechanism, unmodified).
- *Amended 2026-11-27 — DEACTIVATED pending review of its first live firing.*
  `exit-tp-short-option-90` was set to inactive on prod (DB id 103) and dev (DB id 184) per a
  direct operator instruction relayed 2026-11-27. The ids are as reported; they were not
  re-queried in this pass. The seed still ships `"status": "active"`
  ([agent_engine.py:3586](backend/api/algo/agent_engine.py#L3586)). That does NOT re-arm the row
  on restart. `seed_agents()` force-syncs `status` only for the "Ships INACTIVE" category
  ([agent_engine.py:4421-4426](backend/api/algo/agent_engine.py#L4421)), and this agent's
  description carries no such phrase. Re-enable it only after reviewing the first real fire,
  including its staged hold and its rich-alert enrichment.
- Invariant: a `close_position` fired by a `require_release=True` agent never reaches the broker
  without first being staged as a HELD row for operator review; the hold auto-releases on its own
  schedule, re-verifying the live position, unless explicitly cancelled first. Across all 4 sprints,
  zero changes touched `template_attach.py` or any Bracket/GTT code path (confirmed via
  `git diff --name-only <pre-plan-base>..HEAD`).

**Part C — `expiry-day-itm-auto-close` never actually closed anything in production; generic
auto-release wired for `EXPIRY_CLOSE`; `position_matches` refused legitimate netted-residual
releases; MCX netting partner required same contract month; `CANCEL_FAILED` legs re-verified
against broker truth (2026-11-23)** — Follow-up to the 90%-premium entry above: this agent exists
for `EXPIRY_CLOSE` too, not only `AGENT_CLOSE`, and this round found it was structurally dead.
- **Confirmed-live P0: `_action_live_expiry_auto_close` has never closed anything.** Both
  `_al_expiry_context_shim` (`actions_live.py`) and its twin `_v2_expiry_context_shim`
  (`agent_engine.py`) omitted `.now`. `_scope_positions_expiring_today()` reads `ctx.now` inside a
  bare `except Exception: continue`, so every row silently failed to parse and
  `_expiry_preclose_exchanges()` always returned an empty set — confirmed directly by calling the
  real, unpatched functions, not assumed. The action always hit its "no exchange is in its own
  pre-close window" branch and returned. The sibling render helper
  (`_v2_expiry_position_breakdown`, feeding `expiry-day-preclose-alert`) had the identical gap: it
  always rendered nothing. Both now read `now` from `context["now"]` (the key `_build_context()`
  sets), falling back to `timestamp_indian()` only for a hand-built test context.
- **`EXPIRY_CLOSE` holds now get a real `auto_release_at`, reusing Sprint 3's generic infra.**
  `ExpiryEngine.close_positions()` gained an optional `release_policy` param
  (`order_hold._resolve_hold_auto_release_at`'s existing two-shape dict — see the 90%-premium entry
  above). `_action_live_expiry_auto_close` passes `{"after_min": 30, "floor_tier": "high"}` — the
  operator's own instruction: "release it 30 mins if user does not respond, whatever it takes".
  `_task_agent_close_auto_release`'s sweep (`background.py`) widened `_AUTO_RELEASE_CATEGORIES` from
  a hardcoded `{"agent_close"}` to `{"agent_close", "expiry_close"}` — both fall through
  `get_release_handler()` to the same `_DEFAULT_RELEASE_HANDLER`. The per-iteration body was
  extracted to `_agent_close_auto_release_sweep_once(now=...)` for direct testability. A real bug
  in the old loop was fixed in the same pass: it incremented `released` and logged success for ANY
  handler result, including `{"ok": False, ...}` — now it checks `result.get("ok")` honestly, and
  distinguishes a benign race (row no longer HELD — someone else already acted) from a genuine
  failure, which alerts once per row for the process lifetime.
  - **Defense in depth: a HELD row with no `agent_id` can never be auto-released** (the kill-switch
    check needs a real agent). `close_positions()` now refuses outright to stage such a row. The one
    legacy caller that constructed `ExpiryEngine()` with no `agent_id` — `_task_expiry_check`'s own
    09:20 IST `engine.run()` call — is retired; that task now only does its morning detection
    scan/broadcast (confirmed zero frontend/backend consumers of `expiry_day_detected`, kept as a
    harmless ops log line). The real close action is owned exclusively by the
    `expiry-day-itm-auto-close` agent, which always passes a real `agent_id`.
- **`position_matches` refused every legitimate netted-residual release.** An MCX expiry-close
  hold's `quantity` is the NETTING RESIDUAL (`close_positions()` stages `qty=abs(pos.residual_qty)`),
  not the gross symbol quantity — a leg long 2 contracts that nets 1 away against a partner still
  shows net=2 at the broker. The old exact-equality check (`net_qty == want`) refused this every
  time, for both auto-release and a manual operator click. Fixed to sign + magnitude: a SELL-close
  needs the account still net LONG by at least `expected_qty`; a BUY-close needs it still net SHORT
  by at least `expected_qty` — mirrors `_verify_close_still_valid`'s existing rule for the sibling
  `release_repeated_rejection_hold` path.
- **MCX netting partner must be the SAME contract month, not just the same underlying.** An MCX
  option devolves at settlement into a future of its OWN specific contract month —
  `_classify_mcx_group` used to accept ANY held future on the same underlying as a netting partner
  "even if the future itself expires on a different date". Reversed: `_future_matches_option_
  devolvement()` (pure, no-I/O, mirrors `derivatives._resolve_monthly_option_future`'s own regex)
  filters `futs` per group to only the contract each option would actually devolve into.
  - **NTM legs are never used to net away another leg's risk**, from either side of a pair — an
    NTM leg's settlement fate (devolve vs. expire worthless) is genuinely uncertain. Checked
    symmetrically in `_best_opt_partner` (since the walk order is by `|theta|` descending, and an
    NTM leg often carries the largest theta, so it's usually the first leg checked, not the second).
    One carve-out: `_exp_opt_same_contract` (identical strike + type) always nets to the same
    moneyness regardless of band, so a genuine same-strike hedge sitting in the NTM band is still
    allowed. `_best_fut_partner` has no such carve-out (a future is never "the same contract" as an
    option) — an NTM option is refused a futures partner outright.
  - *Amended 2026-11-28 — "SAME contract month" is WRONG for GOLD/GOLDM/SILVER/SILVERM; superseded
    by the real rule below.* This bullet's own premise — that an MCX option's devolvement partner
    is always its SAME-MONTH future — is confirmed false by a live instruments-cache sweep (17,260
    real MCX option contracts, 2026-11-28): a December GOLD option's real settlement partner is the
    FEBRUARY future (the December future's own real expiry, 2026-12-04, is BEFORE the option's own
    real expiry, 2026-12-31), independently corroborated by real put-call parity on live GOLD and
    SILVER quotes. `_future_matches_option_devolvement()`'s same-month-text construction (described
    above) has been replaced — see "MCX option-to-future resolution unified on one real rule" below
    for the fix and the full rationale. The NTM-exclusion and same-contract carve-out described in
    this bullet are unaffected by that fix and remain correct as described.
- **A `CANCEL_FAILED` leg no longer blocks `_exp_leg_in_flight_this_session` forever.** `HELD` and
  `OPEN` rows are still unconditionally blocking. When EVERY unresolved row from today's session is
  `CANCEL_FAILED`, each is re-verified against real broker truth via the new
  `_exp_verify_cancel_failed_leg()` (`get_broker_order_truth`/`apply_order_truth`, the same accessor
  the chase-robustness round above uses) — confirmed genuinely terminal (and reconciled, so it stops
  sitting at `CANCEL_FAILED` forever) → no longer blocking; confirmed still resting at the broker
  with no active chase, or truth unavailable → stays blocking and alerts (action-required,
  `bypass_gates=True`, deduped per row for the process lifetime) — never a silent guess either way.
- **Chase tier table extracted to `chase_tiers.py`** — a pure, zero-import sibling module, so
  `order_hold.py`'s `_floor_minutes_for_tier()` (worst-case chase duration for the auto-release
  deadline clamp) can read the SAME (interval_seconds, aggression_step, max_attempts) table
  `orders_helpers.py:_live_chase_config()` already used, without pulling litestar/msgspec/schemas
  into `order_hold.py`'s import graph. Byte-identical behaviour, including the
  unknown-aggressiveness→"low" fallback.
- Tests: `test_expiry_close_release_part_c.py` (new, 58 tests — position_matches, NTM exclusion,
  MCX contract-month matching, CANCEL_FAILED re-verification, chase_tiers extraction, agent_id
  refusal), `test_expiry_close_release_e2e.py` (new — the mandatory end-to-end test: real condition
  token → real action → real `scan_positions()`/`close_positions()` staging a real HELD row in a
  real sqlite DB → simulated time passage → the real auto-release sweep → the real
  `release_held_order()` → an asserted real chase placement at the correct tier/side/qty/identity;
  only the broker boundary and `chase_order()` itself are mocked), plus updated
  `test_order_release.py`/`test_expiry_logic.py`. Full backend suite: 11166 passed, 0 failed; CC
  gate clean (the e2e test's own orchestrating function was split into several `_e2e_*` helpers to
  stay under the D-grade gate, no behaviour change).
- Invariant: an `EXPIRY_CLOSE` hold always gets a real, resolved `auto_release_at` or is refused at
  stage time — never silently persisted with no deadline. A release's position check accepts a
  partially-netted residual, never only an exact gross-quantity match. An MCX netting partner must
  be the SPECIFIC contract the option would actually devolve into — *amended 2026-11-28: this is
  the earliest listed future with expiry on/after the option's own, NOT always the same contract
  month — see "MCX option-to-future resolution unified on one real rule" below* — and an NTM leg is
  never used to net away risk from either side of a pair.

**MCX option-to-future resolution unified on one real rule — "same month" was wrong for
GOLD/GOLDM/SILVER/SILVERM; four independent resolvers disagreed with each other (2026-11-28)** —
A prior audit found GOLD's own December future (real expiry 2026-12-04) accepted as the netting
partner for a December GOLD OPTION (real expiry 2026-12-31) by the Part C fix above — but the
future had already settled 27 days before the option's own expiry. The real rule, confirmed against
a live Kite instruments-cache sweep (17,260 real MCX option contracts across every listed root,
2026-11-28) and independently corroborated by real put-call parity on live GOLD and SILVER quotes
(GOLD26DEC125000's C−P implied forward landed within ₹6 of GOLD27FEBFUT's real LTP, nowhere near
GOLD26DECFUT's; SILVER26DEC150000/155000 both landed within ₹525 of SILVER27MARFUT, ~₹4,000 away
from SILVER26DECFUT) and by the real GOLD November-2026 devolvement reported by a prior audit (a
held Nov position genuinely devolved into the December future at settlement — exactly as the rule
predicts, since the Nov option's own expiry, 11-27, is before Dec future's 12-04; the specific leg
side/type was not independently re-confirmed in this pass and is attributed to that report):
- **The one rule, for every MCX commodity.** An option's real underlying/devolvement future is the
  EARLIEST listed future for the same root whose OWN expiry is ON OR AFTER the option's own real
  expiry. This degrades to "same month" with ZERO exceptions for every verified monthly-cycle
  commodity (CRUDEOIL, CRUDEOILM, NATURALGAS, NATGASMINI, COPPER, ZINC, MCXBULLDEX — confirmed via
  the sweep), because their future's own expiry is always on/after their same-month option's. It
  differs ONLY for GOLD/GOLDM/SILVER/SILVERM, whose futures trade on a wider-than-monthly cycle
  (GOLD/SILVER: roughly Dec/Feb/Apr/Jun/Aug/Oct; GOLDM/SILVERM: every other month on a shifted
  cycle). No commodity NAME is special-cased anywhere — the branch a root takes is a pure function
  of its own real, live instrument data.
- **Evidence caveats, stated honestly.** The instruments-cache sweep measured where the OLD
  naive-same-month construction disagreed with THIS rule, not an independent ground truth — it
  cannot by itself prove the rule is right, only that it is internally consistent and that naive
  same-month is wrong wherever they diverge. The put-call-parity check is independent corroboration
  of the rule, but was run on a Saturday against zero-volume last-traded prices, restricted to the
  highest-open-interest strikes per root (thinner strikes' implied forwards were visibly noisier),
  and ignored discounting (reasonable for the ~1-2 month horizons involved, not verified further).
  No exception to the rule was found in the sweep, and no currently-listed MCX option's own expiry
  lies beyond every listed future for its root (checked directly; the "fall back to farthest
  listed" case this rule still has to handle in principle was not observed live).
- **Four resolvers previously disagreed — confirmed via a direct SSH call to the real still-
  deployed pre-fix functions on prod (2026-11-28, run from this fix's own development session,
  before any deploy of the fix), not merely inferred from a prior audit**:
  `derivatives.lookup_future_for_option('GOLD26DEC125000CE')` returned the WRONG `GOLD26DECFUT`;
  `derivatives.option_underlying_quote_key('GOLD27JAN125000CE')` returned `MCX:GOLD27FEBFUT` while
  `lookup_future_for_option` on the SAME symbol returned `None`, both calls against the SAME live
  prod instruments cache; `expiry._mcx_devolvement_future_symbol('GOLD26NOV125000CE')` returned
  `GOLD26NOVFUT`, a contract that does not exist; `expiry._future_matches_option_devolvement`
  returned `False` for the real (Nov option, Dec future) devolvement pair and `True` for the wrong
  (Dec option, Dec future) pair.
- **One shared core, in `derivatives.py`.** `resolve_mcx_option_underlying_future(root,
  option_expiry, items)` is the pure, no-I/O rule — an exact-expiry comparison over the already-
  loaded instruments list, backed by a new per-root sorted-futures index
  (`_mcx_futures_by_root_index()`, bounded/keyed the same way as the pre-existing `_instrument_
  index()`). It is NEVER fed `parse_tradingsymbol()`'s approximate "last Friday of the month"
  guess for a monthly MCX option (which carries no day-of-month in its own symbol text) — that
  approximation can land AFTER a verified-monthly commodity's own real future expiry (confirmed:
  CRUDEOIL's Dec 2026 approximate expiry is 2026-12-25, but the real Dec future expires
  2026-12-18 — feeding the approximation into the rule would wrongly roll CRUDEOIL to January).
  Every caller resolves the option's REAL expiry first — an exact instrument-cache lookup by the
  option's own full tradingsymbol — and only calls the shared rule once that lookup succeeds; a
  lookup miss (option not listed) degrades to the pre-existing naive-symbol fallback (quoting
  paths) or to no-match (netting path) — never a guess from the approximation.
- **Four call sites unified**: `lookup_future_for_option`/`_resolve_monthly_option_future` (MCX
  branch only — the NSE/NFO branch is untouched, since every NSE/NFO monthly future's own expiry is
  already on/after its same-month option's by construction). When the option's own row is NOT found
  (purged post-expiry, or a cache-warm race), this branch falls through to the SAME naive same-month
  Pass 1/Pass 2 lookup the NSE/NFO branch uses, rather than returning `None` — keeping this resolver
  and `option_underlying_quote_key` agreeing on identity whenever a fallback is reached, not only
  when the real rule resolves. Safe even for GOLD/GOLDM/SILVER/SILVERM: by the time such an
  option's own row is purged, it has necessarily already reached its own real expiry, so its naive
  same-month future (if listed) is correctly rolled forward by the existing `_matched_or_roll`
  continuity check exactly as before — this fallback is never reached while the option is still
  active and could be mis-resolved to a genuinely wrong month; `option_underlying_quote_key`'s
  `_mcx_nearest_future_symbol` (gained an `option_symbol=` parameter so it can do the exact lookup;
  the old `_MCX_VERIFIED_MONTHLY_FUTURES` hand-verified three-name skip-list is REMOVED — the new
  per-root/per-symbol indices make every MCX commodity cheap to resolve, closing the exact
  perf-vs-safety tradeoff that skip-list represented); `expiry._mcx_devolvement_future_symbol`
  (now reads the option's real expiry via a synchronous, non-blocking `cache.peek_stale(
  "instruments")` — never a fetch, so `classify_prepared`'s own no-I/O contract holds — instead of
  reconstructing `{root}{yy}{mon}FUT` from symbol text); `expiry._future_matches_option_devolvement`
  (now an exact-string compare against the real resolved target, which already carries any MCX
  day-suffix as listed — the old prefix-matching fallback for day-suffix variants is no longer
  needed). `lookup_mcx_future_for_expiry` (options_helpers.py's spot resolver) was deliberately LEFT
  UNCHANGED — it already implemented the same rule correctly (confirmed, not one of the four broken
  resolvers), and refactoring it to share the new core risked its own "still current" liveness
  pre-filter for no correctness gain.
- **A resolved-but-guessed future is never accepted as a genuine netting partner.** The shared
  core falls back to the farthest listed future when NOTHING actually qualifies (a quoting-only
  convenience — "best we can do" for an option with no listed future yet). `_mcx_devolvement_
  future_symbol` explicitly rejects that fallback (`target.x < option.x` check) — only a future
  whose own expiry genuinely is on/after the option's counts as a real devolvement partner.
- **`classify_from_context()`'s approximate `OptionPosition.expiry` is never trusted for this
  decision.** `scan_positions()`'s broker-sourced `OptionPosition.expiry` is exact, but `_opt_from_
  row()` (the `classify_from_context()` adapter used by the `expiry-mcx-risk-alert` condition
  resolver) populates it from `parse_tradingsymbol()`'s approximation. `_mcx_devolvement_future_
  symbol` independently re-derives the option's REAL expiry from the instruments cache by its own
  tradingsymbol every time, rather than reading either caller's `OptionPosition.expiry` field — so
  a NATURALGAS January option (real expiry 2027-01-21, approximate 2027-01-29 — AFTER the real
  January future's own 2027-01-25 expiry) still correctly resolves January, not February, from
  either call path.
- **Cold-cache fail-closed, with a prewarm to keep it rare.** `_mcx_devolvement_future_symbol`
  fails closed (logs a WARNING, resolves no target) when the shared "instruments" cache has never
  been populated in this process — a genuinely hedged leg could then be staged for close by
  `_classify_mcx_group`. `_action_live_expiry_auto_close` (`actions_live.py`) now awaits
  `derivatives._load_instruments_items()` before `scan_positions()`, warming the cache so this gap
  exists only on a process that has never once served an instruments-cache read since restart; a
  loud warning fires if the prewarm itself comes back empty.
- **`_instrument_index`/`_mcx_futures_by_root_index`'s `id(items)` cache now checks identity.**
  `id()` is unique only for an object's lifetime — a cache entry keyed on a bare `id(items)` can
  silently serve a STALE index for an unrelated `items` list that CPython happens to allocate at
  the same freed address (reproduced live via a cross-test-file failure during this fix's own test
  development). Both caches now store `(items, index)` and only honour a hit when `entry[0] is
  items`, closing a latent correctness risk on what is now a real-money netting path, not only a
  test-isolation concern.
- **Downstream propagation, confirmed via `row.underlying_ltp`.** `positions.py`'s `_compute_greeks`
  sets `row.underlying_ltp` from `option_underlying_quote_key` once per distinct option symbol — the
  SSOT every other surface (Greeks, IV, Snapshot Exp P&L, NavStrip P.expiry, Payoff overlay) reads
  from the row itself (see "Payoff chart Exp P&L basis" above). The fix therefore propagates to all
  of them automatically; no separate per-surface change was needed. **Operator-visible consequence**:
  GOLD, GOLDM and SILVER option Greeks, IV calibration, `spot_anchor_contract` and Snapshot/Payoff
  spot anchors now move by the real futures BASIS between the wrongly-assumed same-month contract
  and the real one (confirmed live: about ₹2,100 between GOLD26DECFUT and GOLD27FEBFUT on
  2026-11-28) — this is the fix taking effect, not a regression.
- **Confirmed regression, NOT fixed here — the per-root `spot_prices` map can now collide across
  two held months of the SAME root.** `background.py:_bg_build_underlying_keys`/`paper.py:_paper_
  register_underlying` do NOT "get the same fix for free" — an earlier draft of this entry claimed
  they did; that was wrong. Both build `{root: ltp_key}` via `setdefault`, ONE key per root,
  first-seen wins by `.unique()` iteration order. BEFORE this fix, a GOLD Nov option and a GOLD Dec
  option both resolved to the SAME `GOLD26DECFUT` — no collision, by coincidence of the old bug.
  AFTER this fix, Nov resolves to `GOLD26DECFUT` and Dec resolves to `GOLD27FEBFUT` — two genuinely
  different keys competing for the one `spot_prices["GOLD"]` slot. `expiry.classify_from_context()`
  (line `o.underlying_ltp = float(spot_prices.get(o.underlying) or 0.0)`) reads this per-root map, so
  the `expiry-mcx-risk-alert` condition resolver can price one of the two months' expiring legs
  against the WRONG future — off by the real futures basis (~₹2,100 on GOLD), enough to flip a leg
  across the 2% NTM band and risk a false all-clear. The live auto-close path
  (`ExpiryEngine.scan_positions()` → `_fetch_underlying_ltps`/`_mcx_front_month_symbol`) is NOT
  affected — it resolves its own front-month spot independently, per account, not through this map.
  This is a residual this fix INTRODUCES, not a pre-existing one — flagged for an operator decision
  (e.g. keying `spot_prices` by `(root, month)` or reading each row's own `underlying_ltp` where
  already available), not fixed here.
- **Known residual, NOT fixed here — `_commodity_spot_4b`'s walk-forward fallback
  (`options_helpers.py`).** Reached only when `lookup_future_for_option`/`lookup_mcx_future_for_
  expiry` both fail to resolve a price (e.g. a transient quote failure, or the option itself isn't
  listed). It blindly constructs `futures_symbol_for_expiry(underlying, cursor)` — the SAME naive
  same-month text the broken resolvers used to build — and quotes it directly. For GOLD/GOLDM/
  SILVER/SILVERM that naive symbol is often a REAL, listed, tradeable contract (just the wrong
  one), so this path can silently return a wrong-but-plausible price rather than failing cleanly.
  Narrower after this fix (4a now succeeds far more often for these roots), but not eliminated.
- **Known residual, NOT fixed here — the `/analytics` and `/strategy-analytics` routes' approximate-
  expiry fallback (`options.py`).** Both normally pass the option's own real `leg.expiry`/
  `option_symbol`, so `lookup_future_for_option` resolves correctly. The ONE narrow path where
  `expiry_hint=parsed["expiry"]` (the approximation) reaches `lookup_mcx_future_for_expiry` as a
  fallback is when `option_symbol`'s own lookup fails — in that case `lookup_mcx_future_for_expiry`
  (itself correct when given a REAL expiry) could in principle be fed the unsafe approximate date
  and roll a verified-monthly commodity like CRUDEOIL past its own real future. Pre-existing, not
  introduced by this fix; flagged, not fixed.
- **Frontend — one pre-existing deliberate design, one NEW regression risk this fix introduces,
  both flagged for the frontend agent's domain, neither fixed here.** `resolveUnderlying.js`/
  `findNearestFuture` (`instruments.js`) deliberately resolve a root to its FRONT-MONTH future for
  chart-anchor purposes (Snapshot/Payoff/NavStrip spot-line consistency) — an existing,
  operator-confirmed decision distinct from this fix's per-OPTION devolvement/pricing target, and
  left unchanged; no frontend code independently reconstructs a `${root}${mon}FUT` resolution the
  way the backend's broken resolvers did (`decomposeSymbol.js`'s `composeMonthToken` builds only a
  DISPLAY label, never a quote key). Separately, confirmed by reading the real code (not merely
  inferred): `pageLoad.js:resolveAnchorPollSpot()` matches a strategy leg to the backend's
  `spot_anchor_contract` by comparing `decomposeSymbol(...).month` — the LEG's own option-symbol
  month token — against the anchor future's month token. Before this fix, an MCX option's own month
  and its (wrongly) same-month-resolved future always matched. After this fix, for GOLD/GOLDM/
  SILVER/SILVERM specifically, a leg's own month token can never equal its REAL anchor future's
  month token (that is now exactly the condition under which the two differ), so `anchorMatch` stays
  `null` and the function silently falls through to "first enabled candidate" instead — reopening,
  for a MIXED-MONTH GOLD/GOLDM/SILVER/SILVERM basket specifically, the exact TDAY-at-spot-vs-curve-
  anchor mismatch the 2026-10-23 fix (item 3F, "TDAY-at-spot anchors to the backend's curve anchor")
  closed. A single-month basket is unaffected (the fallback happens to land on the only candidate
  present). Display-only (the Payoff chart's TDAY marker), not Greeks/P&L. A correct fix needs each
  leg's own resolved underlying contract exposed by the backend, which is a cross-layer change —
  explicitly left for the frontend agent, not attempted here.
- Tests: `test_mcx_bimonthly_option_underlying_spot_key.py` (rewritten — the skip-list pinning tests
  are gone, replaced with the real rule's behaviour, the GOLD Dec→Feb case, and the CRUDEOIL
  approximate-expiry-hazard regression), `test_mcx_option_future_resolver_unification.py` (new — the
  cross-resolver agreement invariant, parametrized over GOLD/GOLDM/SILVER/SILVERM/CRUDEOIL/
  NATURALGAS, plus the NATURALGAS quote-key approximate-date regression),
  `test_expiry_close_release_part_c.py` (`TestFuturesDevolvementParity`/`TestClassifyMcxGroupFutures
  ContractIdentity` rewritten with real option+future fixtures and real cache mocking, plus new
  cases: GOLD Dec rejects Dec/accepts Feb, GOLDM Dec accepts Jan, cross-root GOLD-vs-GOLDM rejection,
  the farthest-listed-fallback-is-not-a-genuine-match guard, the live Nov→Dec devolvement replay,
  and the NATURALGAS approximate-expiry-is-ignored regression through the full `_classify_mcx_group`
  path), `test_options_spot.py` (two fixtures gained the option's own instrument row, required now
  that MCX resolution needs an exact lookup), `test_expiry_logic.py` (the `actions_live.py` prewarm
  call-order and empty-prewarm-warning tests). `backend/tests/conftest.py` gained a new global
  autouse fixture, `_reset_mcx_instrument_indexes`, clearing both new/touched module-level caches
  before and after every test (same precedent as the existing `preflight_instr:`/`quote_batch:`/
  NSE-holiday-memo resets) — this is a test-isolation hygiene measure, not a substitute for the
  `id(items)` identity-check fix above, which is the real correctness fix.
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

**Positions loss guard — `day_val` floor raised, rate leaves gated on drawdown-from-peak, co-firing
leaves grouped, guard-alert `extra` masked (2026-11-06; commits `b4972fd0`, `f38db207`, `dc9969c7`)** —
`loss-positions-total` (critical tier, `_LOSS_AGENTS`,
[`agent_engine.py:2316`](backend/api/algo/agent_engine.py#L2316)) drove roughly 90% of urgent pushes
system-wide: 37 fires in 14 days. Most came from a static −₹50,000 `day_val` floor, which was far more
sensitive than the −2.0% `day_pct` leaf. Confirmed: `day_pct` for Positions scope is already
margin-based ([`grammar.py:696`](backend/api/algo/grammar.py#L696)). The fix retunes the existing floor
and invents no new proportional metric.
- **`day_val` floor −₹50,000 → −₹100,000.** Replay of the real 14-day `agent_events` history removes
  exactly 8 marginal fires between −₹50,550 and −₹88,700 that had no co-firing rate leaf. It touches no
  fire that also crossed a rate threshold. The 2026-10-30 incident still fires at the same early point
  (first fire −₹177,300).
- **Rate leaves gated on drawdown-from-peak.** `pnl_rate_abs` / `pnl_rate_pct` now sit behind
  `any[day_val<0, max_drawdown_pnl(30)<=-20000]`
  ([`agent_engine.py:2332-2341`](backend/api/algo/agent_engine.py#L2332)). The gate closes the reported
  false positive: a fast pullback from gains paging as critical while the day was still up. A bare
  `day_val<0` gate would have reintroduced a blind spot. A genuine fast profit-giveback (e.g. +₹600k
  peak bleeding to +₹300k) never crosses zero, so it would never alert for the rest of the session. The
  drawdown leaf reuses the existing `max_drawdown_pnl` factory
  ([`grammar_tokens/metric_max_drawdown_pnl.py`](backend/api/algo/grammar_tokens/metric_max_drawdown_pnl.py)).
  No new grammar, YAML or golden-baseline entry was needed.
- **Drawdown threshold kept loose on purpose (−₹20,000, not symmetric with the −₹100,000 floor).** An
  earlier draft used −₹100,000. Operator correction mid-implementation: "rate of change alert is the most
  important one." The gate must favour still firing on ambiguous cases over suppressing this leaf's
  noise. −₹20,000 is roughly 3–5 minutes of the −₹6,000/min rate floor.
- **Cooldown 30 → 45 min.** `_v2_leaf_should_fire()` enforces cooldown as a hard gate before escalation
  is checked, so a longer cooldown delays the next possible alert however fast the loss accelerates. 45
  is kept modest on purpose: this agent exists to catch a sustained multi-hour grind such as
  2026-10-30's −₹177k→−₹844k.
- **Nesting precedent.** The `all[any[...], any[...]]` shape has a live precedent in
  `loss-positions-underlying-divergence`. `TestNestedConditionLatchKeying` confirms per-leaf latch keying
  and escalation gating are unaffected by the extra level.
- **Replay evidence.** All 36 real fires from the last 14 days were replayed against the new tree, not
  only unit-tested. The 2026-10-30 incident still fires early, the 8 marginal fires are excluded, and no
  other true-positive fire is lost. Two 2026-10-29 rate-only fires (day up at the time) cannot be replayed
  literally: the intraday P&L series is not persisted (checked `perf_snapshots`, `daily_book`,
  `log_events`, other `agent_events`). Given the rate-first priority and the loose threshold, both most
  likely still fire.
- **Migration.** `_ae_sync_existing_builtin()`
  ([`agent_engine.py:2980`](backend/api/algo/agent_engine.py#L2980)) does not force-sync conditions or
  cooldown on an already-seeded row. The narrow content-matched detector
  `_ae_is_stale_loss_positions_total_cond()`
  ([`agent_engine.py:2966`](backend/api/algo/agent_engine.py#L2966)) overwrites only a row still at the
  exact pre-redesign shape, and the sync branch for this slug sits at
  [`:3045`](backend/api/algo/agent_engine.py#L3045). An operator-customised row is left untouched. The
  code-seed change and this migration ship in one commit, because a code-only change would be inert
  against the live row.
- **Known dropped premise, so it is not re-treaded.** Legacy `kind='template'` rows
  `loss-positions-acct-default` and `loss-positions-total-default` were suspected as noise sources. They
  are `status='active'` in the live DB, but `run_cycle` evaluates only `kind='cycle'`, so they have never
  fired. No code change was made for them.
- **Co-firing leaves grouped into one alert body (`f38db207`).** Operator report: several leaves of one
  critical agent crossing in the same cycle (e.g. `day_val`, `day_pct`, `pnl_rate_abs`) rendered as
  near-identical repeated bullets. `_ae_group_alert_rows()`
  ([`agent_engine.py:1633`](backend/api/algo/agent_engine.py#L1633)) groups the rows built in
  `_v2_send_rich_alert` ([`:1832`](backend/api/algo/agent_engine.py#L1832)) by `(section, scope)`
  upstream of both `_tg_alert_body`
  ([`alert_utils.py:1891`](backend/shared/helpers/alert_utils.py#L1891)) and `_email_alert_body`
  ([`alert_utils.py:1982`](backend/shared/helpers/alert_utils.py#L1982)). Telegram/ntfy and email therefore
  render one identical structure.
  - **Merged value only when members genuinely agree.** Replay of 36 real fires, done before the renderer
    was built, disproved the design assumption that co-firing leaves share one `pnl`/`pct`.
    `_v2_extract_pnl_fields` derives `pnl` per metric: `day_val` reads `day_change_val`, while every other
    Positions metric reads lifetime `pnl`. All 19 real multi-leaf groups disagreed. The header therefore
    shows a merged value only when every member agrees. Otherwise it shows a bare `xN` count, and each
    subline carries its own value via `_tg_rule_line(show_own_pnl=...)`
    ([`alert_utils.py:1823`](backend/shared/helpers/alert_utils.py#L1823)). A cleaner but wrong merged
    number was rejected.
  - Single-leaf alerts (17 of 36 in real history) render byte-identical to before. The per-underlying
    `by und:` / `rate:` enrichment lines had the same per-leaf duplication and are now deduplicated once
    per group.
  - ntfy's 3× urgent repeat (`send_count`, keyed on tier) is deliberately untouched. It does not scale
    with leaf count.
- **Guard-alert `extra` masked at the producer (`b4972fd0`).** `_fire_guard_alert()`
  ([`template_attach.py:257`](backend/api/algo/template_attach.py#L257)) passed a raw account into
  `extra={"parent_account": ...}`, while the sibling `template_guard_message()` already masked it for its
  own display string. The fix masks once, at [`:296`](backend/api/algo/template_attach.py#L296), and reuses
  that value for both the message and the `extra` entry. This closes a gap the account-masking invariant
  did not cover: `_AccountMaskFilter` masks only `record.msg` and `exc_text`, never `extra` values. It was
  found by a live audit of a `template_guard` alert.
  - Scoped to this one producer, not a central recursive walk in `_AccountMaskFilter`. `extra` values are
    often structured data that downstream code needs unmasked. `mask_account()` is also not idempotent,
    so a blanket second mask would yield a wrong, plausible-looking value.
  - (**REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11)**: `template_attach.py` and its
    `_fire_guard_alert()` function no longer exist; this bullet is historical record only.)
- Tests: `backend/tests/test_loss_positions_total_drawdown_gate.py` (incl.
  `TestModestPullbackNowFiresPerOperatorPriority`, which uses the real observed −9,199.69/min rate in a
  rising-day scenario), `backend/tests/test_alert_row_grouping.py`. (Correction: no test file named
  `test_fire_guard_alert_extra_masking.py` exists, and no dedicated test currently covers the
  guard-alert `extra`-masking fix on its own — see the inline fix description in the bullet above.
  The producer it covered, `template_attach.py:_fire_guard_alert`, was itself removed in the later
  Bracket/Template/GTT removal, T3.1, 2026-11.)
- Invariant: a critical loss guard never treats a rate-of-change move as noise unless the book is up and
  has not given back a meaningful amount from its session peak. A grouped alert never shows one merged
  number unless its members agree. A structured `extra` value that carries an account is masked at its
  producer.

**Per-underlying divergence alert goes signed (not abs); a confirmed cross-underlying cooldown-
silencing bug fixed; expiry alert and divergence alert both de-noised with per-leg enrichment
(2026-11-26)** — Operator: "too many alerts on the previous day of expiry of mcx... make it
informative", then "even divergence alerts need to be reduced", then described the actual rate-
of-change concept they wanted ("if the rate of change towards exp max profit, that is okay. if it
is away, that needs to be alerted"), picked replacing `loss-positions-underlying-divergence`
outright, then asked to replace the "current rate of change alert" (`loss-positions-total`'s
`pnl_rate_abs`/`pnl_rate_pct` leaves) with the same concept too. A 6-perspective council review
(architect/risk/perf/ux/devil's-advocate/external research) ran before any implementation —
see `~/.claude/plans/lovely-stirring-allen.md` for the full review transcript.
- **The literal "raw intrinsic-value-at-expiry, rate of change" proposal was rejected before
  shipping.** Research found the industry-standard framing for "is this trajectory benign or
  adverse" is Greek-attribution (actual P&L vs. a Greeks/theta-predicted path) — not re-deriving
  intrinsic value across legs. Risk and devil's-advocate independently found the same concrete
  failure mode: a short-premium position sitting near flat spot reads ~0 on a raw intrinsic-value
  rate (neither improving nor deteriorating) while genuinely bleeding cash from theta/vega decay —
  removing the cash `pnl_rate_abs`/`pnl_rate_pct` leaves in favour of that metric would silently
  stop catching exactly the loss class they exist to catch, and would regress the operator's own
  earlier, still-standing instruction ("rate of change alert is the most important one... resolve
  ambiguity toward STILL FIRING, not toward exclusion" — see the "Positions loss guard" entry
  above). **Decision: `loss-positions-total`'s rate leaves and static `day_val`/`day_pct`
  thresholds are left completely untouched.** This is a deliberate deviation from the operator's
  literal instruction, made transparent rather than silently implemented or silently ignored.
- **`loss-positions-underlying-divergence` redesigned to be SIGNED instead of unsigned (slug
  kept).** New metric `underlying_loss_divergence_signed`
  ([`grammar_tokens/metric_underlying_loss_divergence_signed.py`](backend/api/algo/grammar_tokens/metric_underlying_loss_divergence_signed.py))
  = `market − theoretical` (signed; the unsigned `underlying_loss_divergence` sibling was
  *fully removed* — its metric file and catalog row are gone, *amended 2026-11-27*; see the
  "Amended 2026-11-27 — the unsigned sibling is FULLY REMOVED" bullet near the end of this
  entry). Negative means the underlying's actual day
  P&L is UNDERPERFORMING its own Greeks/theta-model-predicted path — moving away from the expected
  decay trajectory, the adverse direction. Positive means outperforming it — benign, never fires,
  however large the gap. Reuses `_underlying_theoretical_loss`/`_metric_underlying_market_loss`
  unchanged — zero new per-cycle baseline work, and NOT blind to theta/vega bleed the way the
  rejected raw-intrinsic-value proposal would have been, because `theoretical` already accounts
  for elapsed-time decay via the frozen-vol Black-Scholes/Black-76 reprice. Condition:
  `all[underlying_loss_divergence_signed<=-100000, any[pnl_rate_abs<=-10000, pnl_rate_pct<=-0.25]]`
  — same magnitude threshold and rate-leaf pairing as before, just signed. Accepted tradeoff: no
  longer catches a pricing anomaly that happens to make the book look BETTER than the model
  predicts — rare and low-stakes next to the adverse case, and `loss-positions-total`'s static
  thresholds remain an independent backstop regardless. Restart migration:
  `_AE_CONTENT_MATCHED_COND_MIGRATIONS["loss-positions-underlying-divergence"]`
  ([`agent_engine.py`](backend/api/algo/agent_engine.py)) force-upgrades an already-seeded row
  still at the exact old unsigned shape; an operator-customised row is left alone.
- **Separate, confirmed, pre-existing bug fixed: agent-level cooldown silenced a genuinely
  different underlying's breach.** `_cycle_in_cooldown()` gates at the AGENT level
  (`agent.status == "cooldown"`, set unconditionally by `_cycle_compute_post_fire_status()` for
  ANY persistent agent that fires, not only action-executing ones). Once underlying A fired, the
  WHOLE `loss-positions-underlying-divergence` agent stopped being evaluated for the rest of the
  cooldown window — silencing underlying B's unrelated, genuinely new breach in that same window,
  not just re-firing on A. This existed since the agent's creation (2026-10-22) at whatever nonzero
  cooldown it held. Same defect class `exit-tp-short-option-90` already worked around. Fix:
  `cooldown_minutes=0` disables only the agent-level gate (`elapsed < 0` is never true);
  per-underlying dedup still applies via `_v2_apply_escalation_gate`'s own fallback —
  `agent.cooldown_minutes or get_int('alerts.cooldown_minutes', 30)` — so each underlying gets an
  independent ~30-min per-leaf cooldown with no cross-underlying silencing. Migration:
  `_ae_sync_divergence_cooldown()` force-syncs an already-seeded stock `10`-minute row to `0`.
  Tests: `backend/tests/test_underlying_loss_divergence_tokens.py::TestFixDCrossUnderlyingCooldownSilencing`
  (drives `_cycle_in_cooldown` and the full `_ae_cycle_eval_and_buffer` dispatch-buffering path
  directly, confirmed to fail against the old nonzero value).
- **`expiry-nfo-risk-alert`/`expiry-mcx-risk-alert` cooldown raised 60→240 min, per-leg
  enrichment added.** Separate fix, same session, same root complaint (too many MCX pre-expiry
  alerts). `_v2_expiry_risk_alert_enrichment()`
  ([`agent_engine.py`](backend/api/algo/agent_engine.py)) appends — never replacing — the generic
  kind/threshold table with a concrete per-leg breakdown: masked account, tradingsymbol, and
  legs are GROUPED by their real expiry date (not days-to-expiry decimal), stating the date once
  per group rather than once per leg row (operator follow-up: "no need to repeat expiry date for
  each symbol row"). A rare mixed-date fire (MCX+NFO legs expiring on different calendar days
  within the same lookahead window) still gets one header per distinct date, soonest-first.
- **Alert-text conciseness audit applied** (operator: "audit all alert text for relevant info
  make it concise without losing consistency and necessary info") — 3 parallel read-only audits
  across `event_agents.py`, `alert_utils.py`, and the rich-alert table/trailing-tag machinery
  found the text was already near floor after ~6 prior verbosity-reduction passes this
  development cycle; 5 concrete, low-risk trims applied: `_render_chase_cancel`'s two-sentence
  closer collapsed to one; `_v2_expiry_morning_preview`'s tentative-framing closer collapsed to
  one; `_v2_exit_tp_short_option_enrichment`'s overloaded sentence split into two short ones for
  scannability; `order_failure_messages()`'s plain-text Telegram/ntfy body dropped a standalone
  `source: {source}` line that was the third mention of the same already-resolved origin fact in
  one message (kept in the HTML email table's own "Source" row, where a structured table is
  expected to enumerate every field). One candidate trim (the scheduled-info-agent body repeating
  `{agent.name}` alongside the header) was deliberately NOT applied — it is a prior, explicitly
  tested, operator-driven fix (`test_scheduled_info_agent_renders_name_and_schedule_not_margin_table`,
  docstring cites the operator's own complaint: "it should clearly tell what the alert is about.
  it is not clear from the alert.") — removing it risks reintroducing that exact complaint.
- *Amended 2026-11-27 — the unsigned sibling is FULLY REMOVED, not "kept".* The
  `underlying_loss_divergence` metric file and its catalog row are gone. Only
  `underlying_loss_divergence_signed` resolves. Four references remain, and none is live:
  (1) the YAML description on the underlying-divergence row
  ([agent_grammar.yaml:638](backend/config/grammars/agent_grammar.yaml#L638)) still says "Pairs
  with ... `underlying_loss_divergence`". This is stale prose only and not yet corrected.
  (2) a docstring example in [agent_evaluator.py:575](backend/api/algo/agent_evaluator.py#L575).
  (3) a docstring in `metric_underlying_loss_divergence_signed.py` (line 6) still says the unsigned
  metric "stays". That docstring is stale and not yet corrected. (4) an intentional literal in the
  pre-redesign shape of `_AE_CONTENT_MATCHED_COND_MIGRATIONS`
  ([agent_engine.py:4087](backend/api/algo/agent_engine.py#L4087)), which must keep matching the
  old row.
- Invariant: a direction-aware ("toward/away from X") redesign of a rate-of-change alert must
  reuse a metric that already accounts for time-value/theta decay (the Greeks-model-predicted
  path), never a raw spot-only intrinsic-value re-derivation — the latter is structurally blind to
  decay bleed. An agent-level cooldown gate must never be the only noise control on a fan-out
  (per-underlying/per-account) scope; `cooldown_minutes=0` plus the per-leaf escalation gate's own
  fallback is the correct shape whenever one key's fire must not silence a different key's breach.

**`loss-positions-total` rebuilt as pure F&O theoretical loss — three independent leaves, no
equity leaf, market-P&L retired outright (2026-11-28)** — Operator: "Instead of looking for market
loss, look for theoretical loss for alert", then "the rate of change alert should happen only in
the negative direction when the total theoretical loss crosses the threshold", then in full:
"1. total theory loss of position, if it crosses threshold. 2. once it crosses threshold, any rate
of change that only increases the theory loss. 3. daily theory loss threshold." Leaf 1 ("total") is
confirmed, explicitly, to be the book's overall/cumulative theoretical shortfall right now, a
LEVEL — distinct from leaf 3 ("daily"), today's own theoretical P&L move, a DELTA.
- **Deliberate, operator-approved scope tradeoff, stated plainly: PURE theoretical, F&O ONLY, no
  hybrid equity fallback.** A pure equity-position loss no longer fires this guard at all, however
  large. `TestEquityOnlyBookNeverFires`
  ([test_loss_positions_total_theoretical_redesign.py](backend/tests/test_loss_positions_total_theoretical_redesign.py))
  pins this.
- **This is NOT the raw-intrinsic-value-at-expiry metric a 6-perspective council rejected on
  2026-11-26 for this exact agent** (see the entry above). Both new leaves reuse the SAME
  frozen-vol Black-Scholes/Black-76 reprice machinery already shipped and council-approved for
  `underlying_loss_divergence_signed` — genuinely decay-aware, not spot-only.
- **Leaf 1 (`theoretical_total_loss`) and leaf 3 (`theoretical_daily_loss`) are two different
  computations with two different reference points, not the same number read twice.** Leaf 3
  reuses the EXISTING per-session frozen baseline (`alert_state['underlying_theo_baseline']`,
  `agent_engine._update_underlying_theo_baseline`) — a delta since this morning, UNCHANGED from
  `_theo_reprice_leg`'s own existing behaviour (including its pre-existing "uses the baseline's
  own frozen qty" quirk). Leaf 1 is since-ENTRY: `Σ live_qty × (model_price_now − avg_cost)`
  across every F&O leg, where `avg_cost` comes straight off the position row, not a new
  baseline-capture mechanism. Both share ONE per-underlying walk,
  `grammar._underlying_theo_legs_since_baseline_and_entry` /
  `_theo_leg_since_baseline_and_entry`, via the algebraic identity `model_price_now − avg_cost =
  (leg_since_baseline / b_qty + ltp_base) − avg_cost`, where `leg_since_baseline = _theo_
  reprice_leg(b, S_now, now)` — exact for an option leg; for a futures leg it holds only because
  a future's own "model price now" is defined as `ltp_base + (S_now − S_base)` (the future's own
  BASIS at baseline time, held constant while spot moves) — comparing `avg_cost` (a future's own
  fill-price terms) against the raw underlying spot directly would be wrong, since
  `ctx.spot_prices` holds the index, not the future's own price.
  `TestLeaf1DiffersFromLeaf3::test_deep_in_red_since_entry_but_flat_today_fires_leaf1_only`
  constructs a position opened days ago, deep in the red since entry, but flat/positive today —
  leaf 1 fires, leaf 3 does not.
- **Leaf 1 uses the LIVE position qty, not the baseline's frozen qty — a fix found by review,
  not in the original plan.** The first implementation multiplied the since-entry term by the
  BASELINE's own frozen `b['qty']`, inherited from `_theo_reprice_leg`'s internal usage. After an
  intraday partial close (300 lots → 100 lots), that would have scaled leaf 1 by the STALE 300 for
  the rest of the session — a 3× phantom loss, and the same error in the other direction after an
  add. The fix: `leg_since_baseline / b_qty` recovers the PER-UNIT model-price delta, and the
  row's own LIVE `quantity` scales the since-entry term — correct regardless of size changes since
  the baseline was captured. Leaf 3 is deliberately NOT changed by this — it keeps using the
  baseline's own frozen qty, same as the pre-existing `underlying_theoretical_loss` metric.
  `TestPerUnitQtyScalingAfterPartialClose` pins both the partial-close and the blended-add case,
  plus a `b_qty==0` guard (unavailable, never a division-by-zero).
- **A missing `average_price` must never read as `avg_cost=0` — a fix found by review, not in the
  original plan.** The first implementation used `float(row.get('average_price') or 0)`, the
  SAME pattern used elsewhere in this codebase for genuinely optional numeric fields — but here,
  a missing/zero avg on a SHORT leg (negative qty) fabricates `qty × (price_now − 0)`, the entire
  notional, as a "loss" out of thin air, firing a critical alert on missing data. This is exactly
  the risk for the operator's own short-premium book. Fixed: a missing, NaN, or non-positive
  `average_price` makes `since_entry` (leaf 1's building block) unavailable for that leg (no
  `or 0` fallback at all) — never a fabricated value, per CLAUDE.md's missing-vs-zero convention.
  Verified by STATIC CODE READING (not a live SSH dump — flagged honestly, not overclaimed): all
  three live brokers' own positions-row normalisers (Kite's native field;
  `_dhan_normalise_one_position` in `dhan.py`; the positions builder in `groww.py`) explicitly
  populate `average_price` on every row, and `broker_apis.py` itself has dozens of existing,
  already-production call sites reading this exact column for P&L math — its universal presence
  is an existing load-bearing assumption of the WHOLE positions pipeline, not a new one this
  redesign introduces. `TestMissingAverageCostTreatedAsUnavailable` pins the missing/NaN/zero/
  valid cases.
  - **The all-or-nothing walk is now SPLIT per output, not one combined gate — fixed on a third
    review round, "strongly recommended" and then confirmed necessary.** The first fix (above)
    coupled leaf 1 and leaf 3 through one shared per-leg result: a bad `average_price` blinded
    BOTH, even though leaf 3 has no conceptual need for `average_price` at all — cutting against
    the operator's own standing "resolve toward still firing" priority for this exact guard class
    (see the "Positions loss guard" entry above). `_theo_leg_since_baseline_and_entry()` now
    returns `(since_baseline, since_entry)` where EITHER may independently be `None`:
    `since_baseline` is `None` only when the reprice itself fails (no baseline, malformed
    baseline, numeric BS/76 failure) — the SAME condition the existing `underlying_theoretical_
    loss` metric already uses. `since_entry` is ADDITIONALLY `None` on a bad `average_price` or a
    zero baseline qty. A leg can therefore contribute to leaf 3 while being unavailable for leaf
    1, never the reverse. The per-underlying walk
    (`_underlying_theo_legs_since_baseline_and_entry`) tracks two SEPARATE all-or-nothing flags —
    one leg's bad avg still blinds leaf 1 for the WHOLE underlying (unchanged all-or-nothing
    policy for `since_entry` itself), but leaf 3 for that same underlying stays available.
    `TestMissingAverageCostTreatedAsUnavailable::test_shared_walk_decouples_the_two_outputs_directly`
    and `::test_one_bad_leg_still_blinds_the_whole_underlyings_since_entry` pin both the
    decoupling and the still-all-or-nothing-per-output policy.
- **Leaf 2 (`theo_total_rate_abs`/`theo_total_rate_pct`) is gated on leaf 1 itself having crossed
  its own threshold** — `all[theoretical_total_loss<=-100000, any[theo_total_rate_abs<=-6000,
  theo_total_rate_pct<=-0.25]]`, directly implementing "only... when the total theoretical loss
  crosses the threshold." `<=` against a negative threshold is already one-sided, so a recovering
  (positive) rate can never satisfy it — no extra sign check needed. The retired drawdown-from-peak
  mechanism (`any[day_val<0, max_drawdown_pnl(30)<=-20000]`, see the "Positions loss guard" entry
  elsewhere in this file) does NOT carry over; it is replaced outright, not kept alongside.
- **History writer and the composition-reset guard.** `agent_engine._update_portfolio_theo_total_history`
  appends `(now, value, pct)` to a new `alert_state['pnl_history'][grammar.
  PORTFOLIO_THEO_TOTAL_RATE_KEY]` bucket (`('positions_theoretical_total', 'TOTAL')`) once per
  tick, called from `run_cycle` right after `_update_underlying_pnl_history`, wrapped in a
  try/except at the call site (belt-and-suspenders — this call sits upstream of EVERY agent's
  evaluation that tick, so an uncaught exception here must never abort the whole cycle). Leaf 1 is
  a LEVEL carrying a constant per-leg offset for every F&O leg currently in the book — opening,
  closing, or partially closing ANY leg steps this level with ZERO real P&L movement, and closing
  a profitable leg is a NEGATIVE step that could falsely read as "the book is bleeding" to the
  rate window. The composition guard is TWO independent signals, EITHER changing clears the
  bucket: (1) `_portfolio_theo_total_composition()` — the exact `frozenset` of `(tradingsymbol,
  quantity)` for every non-flat F&O leg, catching a trade; (2) `grammar._portfolio_theoretical_
  contributing_underlyings()` — which underlyings successfully contributed to leaf 1 THIS tick,
  catching an underlying flipping between available/unavailable with the SAME leg set (a
  baseline-capture race, a transient spot-feed gap, an expiry-day IV-calibration failure). The
  narrower residual an earlier draft of this entry flagged as unfixed (availability flip with no
  trade) is CLOSED by signal (2) — found cheap to close once reviewed, since the aggregator
  already computes which underlyings contributed. `TestAvailabilityFlipClosesCompositionResidual`
  pins it. `_portfolio_theo_total_composition()` and its sibling `_theo_leg_is_non_flat()` use
  `grammar._theo_safe_qty()`, never a bare `int(...)` — a NaN `quantity` (`int(float('nan'))`
  raises `ValueError`) would otherwise abort this ONE unguarded call for every agent that tick, not
  just this leaf. `TestCompositionGuardSurvivesMalformedQuantity` pins this directly against the
  real writer.
- **`pct` is computed, not left permanently None.** `theo_total_rate_pct` reads `value /
  pnl_math.account_margin_base(df_margins, 'TOTAL') * 100` — the SAME margin-base denominator
  `day_pct`/`pnl_pct` already use for Positions-scope percentages — so the token isn't structurally
  inert the way `_update_underlying_pnl_history`'s own pct slot deliberately is (no per-underlying
  margin denominator exists). `None`, never `0`, when margin data is unavailable. Verified this
  resolves on a real prod row, not merely in a hand-built test fixture: the REAL 2026-10-30
  prod fire captured in `test_alert_row_grouping.py`'s own fixture data carries a real
  `day_change_pct_margin` value on its TOTAL row, which `metric_day_pct.py` can only have produced
  from a successful `account_margin_base(df_margins, 'TOTAL')` resolution — direct evidence that
  `df_margins` genuinely carries a `'TOTAL'` row on the live path, not merely an inference from a
  sibling metric's code.
- **Render fix: the theoretical metrics show their OWN value, not the row's market `pnl`.**
  `_v2_extract_pnl_fields`'s generic Positions fallback (`day_val` reads `day_change_val`, every
  OTHER Positions metric reads lifetime `pnl` — see the "grouped alert body" entry elsewhere in
  this file) would otherwise show a misleading market number next to a theoretical threshold. A new
  `_THEORETICAL_LOSS_METRICS` set routes `theoretical_total_loss`/`theoretical_daily_loss`/
  `theo_total_rate_abs`/`theo_total_rate_pct` to trust the match's own already-resolved `value`
  directly — the same precedent `_ae_funds_pnl` already established (Fix #3/#4).
- **Render fix: no market enrichment, and no duplicate leaf, in the full alert body — both found
  by review, not in the original plan.** `_v2_enrich_position_alert()` normally attaches a
  market "by und:" per-underlying breakdown (from `df_positions`'s own `pnl` column) and, for
  static-kind leaves, a market "rate:" readout from the `('positions', scope_label)` pnl_history
  bucket — both now return empty/`None` outright for `_THEORETICAL_LOSS_METRICS`, since either
  would show real market numbers next to a theoretical threshold. Separately: leaf 1
  (`theoretical_total_loss`) appears BOTH as a bare top-level `any[]` item AND as leaf 2's own
  gate leaf inside the nested `all[]` — `_eval_all`'s own AND-join logic (Fix #2/Fix B,
  agent_evaluator.py) legitimately re-includes a satisfied gate leaf's match in its own output, so
  when leaf 2 fires, `evaluate()`'s raw output genuinely contains leaf 1's match TWICE. A new
  `_v2_dedup_exact_matches()`, applied at `_cycle_evaluate_agent`'s own single production call
  site (so every agent benefits, not just this one), collapses an exact duplicate before anything
  downstream (buffering, latching, rendering) sees it.
  - **Scope correction, caught by a third review round (SCOPE DISCIPLINE — this fix touches every
    agent, not just this one).** The first version keyed the dedup on
    `(metric, scope, op, threshold, value, account, underlying)` only — no per-row identity. A
    GENUINE multi-row fan-out — e.g. a custom agent gating `is_itm == 1` on `positions.
    expiring_today` with a `$row`-targeted `close_position`, where TWO different ITM legs of the
    same account/underlying both produce `value=1.0` — would have shared that exact key and
    collapsed to one match, silently skipping the second leg's close. Fixed: `row.get(
    'tradingsymbol')` is now part of the key. The TOTAL-scoped matches this fix was built for
    carry no per-symbol row at all, so every member still keys on `None` there and collapses
    correctly; a genuine per-symbol fan-out does not. A match with NO `'metric'` key at all (a
    `not` synthetic match, or a bare `log`-leaf match — neither carries one) is now passed through
    UNCONDITIONALLY, never deduped — every such match would otherwise share one key and collapse
    to a single survivor. `TestDedupExactDuplicateMatches::test_dedup_does_not_collapse_two_
    distinct_rows_in_a_multirow_fanout` and `::test_dedup_never_collapses_matches_with_no_metric`
    pin both. `TestRenderSuppressesMarketEnrichmentForTheoreticalMetrics` and the rest of
    `TestDedupExactDuplicateMatches` pin the render-suppression fix and the original duplicate
    case, including a test that first confirms the raw (pre-dedup) duplicate genuinely exists
    before testing the fix.
- **Migration also syncs the stale description, slug-scoped.** `_ae_sync_loss_positions_total_
  description()` fires INSIDE the SAME one-time old-shape-match branch
  `_ae_apply_content_matched_cond_migration` already gates on (never re-derived against the
  already-migrated shape, which would risk stomping an operator's custom description on every
  later restart) — an inactive row migrated to the new conditions but left with its OLD
  description would show the retired "-2% of total margin" market-P&L wording on /agents, right
  before the operator decides whether to re-enable it. Deliberately scoped to `loss-positions-
  total` only, not generalized to every entry in `_AE_CONTENT_MATCHED_COND_MIGRATIONS` — the
  existing test suite for two OTHER entries in that table (`expiry-nfo-risk-alert`,
  `loss-positions-underlying-divergence`) exercises the generic migration function against a
  minimal test double with no `description` attribute at all; a generic sync there would have
  raised `AttributeError` (caught live by the full test suite, not merely reasoned about).
- **Known, flagged limitation — frozen σ cannot see vega moves.** Neither leaf ever reads a live
  option premium again after baseline capture — only live spot and live time-to-expiry. A pure
  IV-spike loss on a short-premium book, with no theta decay and no spot move, fires NOTHING here.
  `TestFrozenSigmaCannotSeeVegaMoves` proves this structurally (the reprice primitive's only
  parameters are the frozen baseline, live spot, and live clock — no live premium at all), rather
  than faking a vega-spike fixture that the frozen-σ model could never represent anyway.
- **Confirmed, FLAGGED, NOT fixed here — a pre-existing gap in the EXISTING
  `underlying_theoretical_loss`/`underlying_loss_divergence_signed` metrics.** Kite keeps an
  intraday-closed leg's row at qty=0 rather than removing it. `_underlying_theoretical_loss`'s row
  filter does not exclude a qty=0 row, so if an underlying carries one open leg and one closed leg,
  the closed leg has no baseline entry (baselines are dropped for flat legs), and the WHOLE
  underlying returns None — even though the open leg alone is fine. `TestUnderlyingTheoreticalLossQtyZeroLegGapConfirmed`
  reproduces this against the existing function directly. The NEW per-underlying walk
  (`_underlying_theo_legs_since_baseline_and_entry`, shared by leaf 1 and leaf 3) filters to
  non-flat legs BEFORE consulting the baseline, so it does NOT inherit this gap — but leaf 3 is
  therefore NOT a literal passthrough of the existing `_underlying_theoretical_loss` function; it
  is a new, qty-filtered walk computing the same conceptual value. `underlying_theoretical_loss`/
  `underlying_loss_divergence_signed` themselves are left untouched (out of scope; they're already
  shipped and active).
- **Skip-the-gapped-underlying policy applies at the UNDERLYING level for both leaves**, not the
  leg level the plan's own draft wording first suggested — a leg's reprice failure anywhere inside
  an underlying makes that WHOLE underlying unavailable (never a partial sum), matching
  `_underlying_theoretical_loss`'s existing all-or-nothing policy. A gapped underlying is then
  skipped (not zero-filled) when summing the portfolio total, per the operator-agreed policy.
- **Migration.** `_AE_CONTENT_MATCHED_COND_MIGRATIONS["loss-positions-total"]`
  ([agent_engine.py](backend/api/algo/agent_engine.py)) force-upgrades a row still at the exact
  drawdown-gated market-P&L shape — confirmed byte-for-byte identical on both prod and dev via a
  direct DB read before this edit (both `status='inactive'`, untouched by this migration; `status`
  is never force-synced here). The EARLIER, independent migration from the ANCIENT pre-drawdown-gate
  shape (`_LOSS_POSITIONS_TOTAL_OLD_COND`/`_ae_is_stale_loss_positions_total_cond`) is unchanged and
  still correct on its own terms.
- **Status unchanged — ships inactive, same as before.** `loss-positions-total` was already
  `status='inactive'` on both prod and dev at the time of this redesign (an operator choice this
  change does not touch or override).
- **Threshold and behaviour flags for the operator — corrected after review; an earlier draft of
  this entry got the daily-refire claim wrong.**
  - **Leaf 1 RE-FIRES on the first tick of every new session, not just at −200000 escalation.**
    The per-leaf latch (`_V2_LATCH`) is wiped at trading-day rollover (`_maybe_reset_v2_state()`,
    documented in the "Alert evaluation and latching" entry above). A carried losing book
    therefore produces a fresh critical-tier leaf-1 alert on the FIRST tick of every session it
    stays in the red past −100000 — escalation to −200000 only governs a SECOND fire WITHIN the
    same session, not across days.
  - **Leaf 1 starts each session anchored to the market, then diverges.** σ is calibrated from
    the leg's own LTP the first tick it's seen each session (`ltp_base`). At that SAME tick,
    `leg_since_baseline` is 0 by construction (no spot/time has moved yet), so leaf 1 reduces to
    `live_qty × (ltp_base − avg_cost)` — essentially today's morning mark-to-market unrealised
    P&L, i.e. close to the MARKET figure this redesign exists to move away from. It only
    genuinely diverges from market as the session progresses and spot/time move while σ stays
    frozen — the decay scenario `TestThetaDecayFiresLeaf1AndLeaf3` exercises.
  - **Leaf 2 goes blind for roughly 15 minutes after ANY trade.** The composition guard (above)
    clears the rate bucket on a trade. `windowed_rate()` (agent_evaluator.py) needs ≥3 samples
    spanning ≥80% of the rate window before it returns a value — at the 5-minute performance-poll
    cadence, that is ~3 polls, ~15 minutes, before leaf 2 can fire again. On a heavily-traded day,
    leaf 2 is mostly inert.
  - **Within a single session with NO trades, rate(leaf 1) and rate(leaf 3) are numerically
    identical** — they diverge only across a multi-day holding period, or around a trade (per the
    composition guard, above).
  - The default thresholds (−100000 / −6000 / −0.25) reuse the agent's pre-existing numbers and
    may need operator tuning once exercised against real theoretical values, which run on a
    different scale than market P&L.
- Tests: [test_loss_positions_total_theoretical_redesign.py](backend/tests/test_loss_positions_total_theoretical_redesign.py)
  (48 tests — decay fires both leaves, the structural vega-blindness proof, equity-only never
  fires, leaf1-vs-leaf3 divergence, leaf 2 gating in both directions, nested-latch keying under the
  new tree, skip-gapped-underlying policy for both aggregators, the confirmed qty=0 gap in the
  existing `underlying_theoretical_loss`, the missing-average_price fix, the per-unit-qty-scaling
  fix, the composition guard's malformed-quantity safety and its availability-flip closure, the
  render-suppression and dedup fixes, and the migration including its description sync).
  `test_loss_agents.py::TestLossPositionsTotal` and `TestConditionTreeStructure::
  test_loss_positions_total_condition_tree` rewritten for the new leaf names (the 3-top-level-items/
  1-nested-all[] STRUCTURE is unchanged). `test_agent_action_fanout.py::test_loss_positions_total_multi_leaf_coincident_breach`
  re-pointed at the new leaf names at the same top-level indices (0 and 2). `test_loss_positions_total_drawdown_gate.py`
  trimmed to keep only its still-valid `TestMigrationHelper` (the ancient-shape migration);
  its three retired scenario classes are superseded by the new file.
  `test_baseline_gap_loss_guard_blind_spot.py` re-pointed at `loss-positions-acct` (which still
  reads day_val/day_pct off the same feed) with a new structural confirmation that
  `loss-positions-total` itself no longer reads market P&L at all.
- Invariant: this guard never reads market P&L (`day_change_val`/`pnl`/`day_change_percentage`)
  again. Every leaf's value is a frozen-vol theoretical reprice or a rate of one. A gapped
  underlying is skipped, never zero-filled, and a single bad leg takes down only its own
  underlying, never the whole portfolio sum. A missing/invalid `average_price` is never coerced
  to a fabricated loss. The composition guard that protects leaf 2's rate window must never raise
  on malformed input — a bad row is excluded, not a reason to abort every other agent's tick.

**Fan-out actions (`cancel_all_orders`, `chase_close_positions`) can scope by role/user as well as
account (2026-10-31, operator: "I should be able to select an account in actions... for accounts,
roles, users, etc. If the parameters are not mentioned, it should be for all")** — `place_order`/
`order`/`modify_order`/`cancel_order`/`close_position` are single-target actions (exactly one
account + one order/position) and are out of scope for this — confirmed by audit, nothing to add
there. `cancel_all_orders` and `chase_close_positions` are the genuine fan-out actions and already
had `scope: total|account`; `scope` gained `role`/`user`, deliberately restricted to `role='trader'`
— the only role with a real per-user `assigned_accounts` list (`_FIRM_WIDE_ROLES` in `rbac.py` —
every other role sees all accounts regardless of list contents, so "accounts for role=admin" has no
well-defined answer). `scope=role` requires `role='trader'` and resolves to the UNION of every
trader-role user's own accounts; `scope=user` requires a trader-role username and resolves to that
one user's own accounts. Either raises `ValueError` for a non-trader role/user rather than silently
resolving an empty or wrong set. An empty resolution (no matching trader, or a trader with no
accounts assigned) narrows to ZERO accounts/positions — the existing trader fail-safe convention,
not an error.
- `_al_resolve_scope_accounts()` / `_al_accounts_for_trader_role()` / `_al_accounts_for_trader_user()`
  ([`actions_live.py`](backend/api/algo/actions_live.py)) are the shared resolvers.
  `cancel_all_orders_scoped()` keeps the pre-existing `account` param's "narrows whenever set,
  regardless of scope" behaviour unchanged (backward compat); `role`/`user` narrow WHICH brokers are
  even considered, orthogonal to and composable with that. `_chase_resolve_positions()` (for
  `chase_close_positions`) routes `scope`/`account`/`role`/`user` straight through
  `_al_resolve_scope_accounts()` — `account` there only narrows when `scope=='account'` (chase's own
  pre-existing, different-from-cancel_all convention, unchanged).
- `_al_positions_filter()` accepts either a single account string or an iterable of accounts.
  **Bug caught by its own test**: a bare `elif scope_accts:` on an iterable would have treated an
  explicit empty list (a role/user query matching nobody) as falsy and silently fallen through to
  "keep everything" — the exact falsy-empty-collection trap this file flags elsewhere (e.g. the
  `events=[]` alert-routing entry). Fixed to `elif scope_accts is not None:`.
- `POST /api/orders/cancel-all` (`CancelAllOrdersRequest`/`Response`) gained `role`/`user` fields,
  passed straight through to the same shared helper — no duplicated refusal logic.
- Deliberately NOT extended to the paper/sim position-scope mirrors (`_live_positions_in_scope`,
  `_sim_positions_in_scope`) — live-only for now, per Scope Discipline; flagged, not silently
  propagated to those sibling paths.
- Tests: `test_action_scope_role_user_2026_10_31.py` (resolvers, `_al_positions_filter`'s is-not-None
  fix, broker-loop role/user narrowing, backward-compat no-op when role/user are omitted).
- Invariant: omitting role/user entirely is a complete no-op — every already-saved agent using
  `scope='total'`/`'account'` behaves identically to before this change.

**Every alert must explicitly show paper/sim/replay mode; live stays silent (2026-10-31, operator:
"the alerts should show paper and simulation mode explicitly in alert notification ... this
functionality should be in the base code for all alerts")** — Mode labeling was scattered and
incomplete before this fix: `_v2_send_rich_alert()` blanked its own `mode_tag` entirely during sim
mode (`'' if sim_mode else _agent_execution_mode_tag(agent)`) and never considered `replay_mode` at
all, so a sim/replay alert that reached a channel (sim: only when `simulator.notify_during_run` is
explicitly on; replay: unconditionally — see the "deferred replay risk" entry this re-audit
reopened) read identically to a real live breach. `send_summary()`/`_render_summary`
(`event_agents.py`) hardcoded `sim_mode=False, mode_tag=""` unconditionally, so a summary fired via
the `send_summary` DSL action inside a sim/replay cycle carried no tag either.
- **Fix moved the derivation into `dispatch_payload()`** (`alert_utils.py`) — the one shared base
  dispatcher every alert type funnels through. It now accepts `replay_mode` alongside the existing
  `sim_mode`, and whenever a caller doesn't pass a more specific `mode_tag`, derives both the
  `[SIM]`/`[REPLAY]` bracket tag AND the `SIMULATOR `/`REPLAY ` word-prefix (on the Telegram/email
  prefix and title) AND the red warning banner (`_build_tg_warning_block`/`_build_email_banners`,
  now both accepting `replay_mode`) itself — a caller only needs to pass its own two booleans, not
  pre-compute anything. **Live mode (both flags False, no explicit `mode_tag`) resolves to `''`
  everywhere** — no pill, no prefix, no banner; per the operator's explicit "for live, pill is not
  required, as it is assumed to be default."
- `_agent_execution_mode_tag(agent, *, sim_mode=False, replay_mode=False)`
  (`agent_engine.py`) — precedence **replay > sim > paper > live**. replay/sim are properties of the
  WHOLE cycle (synthetic/historical data), so they tag unconditionally, regardless of whether the
  specific agent has a broker action — unlike the paper check, which only tags an agent that would
  actually place a (simulated) order (`BROKER_ACTIONS` intersection non-empty) and only applies on
  the prod branch (`execution.paper_trading_mode`).
- `_ae_dispatch_survivor_entry` (the real alert-send path) now reads `entry.get('replay_mode',
  False)` — it already carried this key (set alongside `sim_mode` at buffer time) but never read it,
  the exact gap a prior replay-risk audit had flagged as still open.
- `send_summary()` gained `sim_mode`/`replay_mode` params; the `send_summary` DSL action
  (`grammar_tokens/action_send_summary.py`) threads them from its own `context` (it can fire inside a
  sim/replay cycle). The background cron-driven open/close summary (`background.py`) never passes
  either — it is always a real market-hours task — so it is unaffected and stays silent/live.
- Bracket tag uses the short `[SIM]`/`[REPLAY]` form (matching `_agent_execution_mode_tag`'s own
  convention) — deliberately distinct from the longer `SIMULATOR`/`REPLAY` word used for the
  prefix, which is a separate, pre-existing convention this fix extends rather than replaces.
- Tests: `test_alert_mode_labeling.py` (dispatch_payload + `_agent_execution_mode_tag` precedence,
  including the explicit-tag-never-overridden and live-stays-silent cases),
  `grammar_tokens/test_action_send_summary.py` (context threading).
- Invariant: a caller that knows its own `sim_mode`/`replay_mode` gets a correct tag/banner for free
  by passing them to `dispatch_payload()` — it must never need to pre-compute the bracket text
  itself unless it has agent-specific information (the paper case) that the base dispatcher lacks.

**`diagnose_live_failure`'s post-failure margin re-check must never assert a root cause it can't actually
distinguish (2026-10-31, live operator-reported incident)** — When a real `place_order` call fails with
Kite's own "Insufficient funds" error, `backend/api/algo/actions_preflight.py:diagnose_live_failure()`
re-runs `basket_order_margins` as a secondary data point. Live-observed: a genuine, tiny shortfall
(₹32,131 short on a ₹10.37M requirement) during the account's heaviest concurrent trading minute of
the day — the re-check ran moments later, after other chase/basket orders on the same account had
settled and freed margin, and came back clean. The old message asserted **"likely segment permission"**
as if this re-check could distinguish a transient, already-recovered shortfall from a genuine
account-permission issue — it cannot, because it runs strictly after the fact and `basket_order_margins`
succeeding only proves margin was sufficient AT THAT LATER MOMENT, not at the time of the original
failure. It also discarded Kite's own original error (the one authoritative source for the real
required/available figures at failure time) after only a `logger.debug()` line. Fixed: the message now
states what was actually observed ("margin now reports sufficient via basket_margin (re-checked after
the failure — may have recovered since...)") without asserting a cause, and appends the original
`kite_error` text verbatim so the real shortfall figures reach whoever reads the alert. Test:
`test_diagnose_live_failure_message.py`. Invariant: a diagnostic that runs after a race-prone window
must describe what it observed, never assert a specific root cause it cannot actually distinguish from
the alternative.

**MCX underlying-spot future resolution must key off the FUTURE's own expiry, never the paired option's (2026-10-15, live operator-reported incident)** —
`backend/api/algo/derivatives.py:lookup_future_for_option()` → `_resolve_monthly_option_future()` →
`_matched_or_roll()` previously ALSO rolled the resolved underlying future to next month when the
*option's own* instrument row showed an expiry on/before today (`_check_option_expired`, now
deleted), even while the SAME-month future itself was still clearly live. MCX commodity options
routinely expire ~3-5 business days BEFORE their same-month future — e.g. CRUDEOIL's October
option's own last trading day was 2026-10-15, while the October future didn't expire until
2026-10-19 — so this fired every single month for several days, not on a rare edge case. Live
symptom: "option prices are correct [they use a different, unaffected lookup —
`option_underlying_quote_key()`/`futures_symbol_for_expiry()` in the same file], underlying prices
are not correct because of wrong future reference" — the Derivatives Snapshot/Payoff underlying
spot silently referenced next month's future for several days every month. Fix: `_matched_or_roll()`
now returns the matched future whenever ITS OWN expiry is still in the future
(`inst.x > today_iso`), full stop — an option reaching its own earlier scheduled expiry says
nothing about whether the future it's paired with is still live. Test:
`backend/tests/test_options_spot.py:test_option_on_its_own_expiry_day_does_not_roll_past_a_still_live_future`
(constructs both the current- and next-month future so a regression is caught, not masked by a
single-candidate fallback — confirmed to fail against the pre-fix code, reproducing the exact
reported bug). **The `inst.x > today_iso` compare above was itself superseded the very next day
— see the entry immediately below.**

**MCX virtual-root / underlying-spot future resolution must stay on the current contract through its OWN entire expiry day, rolling only at next market-open 08:00 IST (2026-10-16, live operator-reported incident, amends the entry above)** —
The fix directly above only addressed the PAIRED OPTION's expiry rolling the future early; the
future's OWN `inst.x > today_iso` compare it introduced had the exact same bug class one level
up — on the FUTURE's own expiry day, `inst.x > today_iso` is False the moment the calendar date
rolls over to the expiry date (hours before settlement), so the virtual root/underlying-spot
resolver rolled to next month's future immediately, not at session close. Operator: "on expiry
day, [the virtual root] should continue to use the current day underlying... [o]nly on the next
market open day at 8:00 AM it should be reset to next month future." Three sites carried this
pattern — all now delegate to a single new helper, `is_mcx_future_still_current(expiry_iso,
now_ist=None)` in `backend/api/algo/expiry_freeze.py` (mirrors the existing position-side freeze
rule `expiry_status`/`is_live_row_past_freeze_window`, but takes the real instrument `inst.x`
directly rather than re-deriving expiry from symbol text): (1) `symbol_resolver.list_active_futures()`
— MCX-conditional branch, feeds `background.py:_add_mcx_spot_anchors()` (the virtual-root ticker
alias — the originally reported symptom), `resolve_symbol()`, `lookup_mcx_front_month_future()`,
and watchlist.py/symbols.py MCX lookups, all for free since they delegate to this one function;
(2) `derivatives._matched_or_roll()` — gated on `inst.e == "MCX"` so NSE/NFO monthly-option
resolution (which also calls this function) keeps its plain `expiry > today` compare unchanged;
(3) `derivatives.lookup_mcx_future_for_expiry()` — its own inline filter carried a now-corrected
stale comment ("operator: 'when options expire consider the next crudeoil future as the spot'")
reflecting the exact pre-2026-10-15 assumption already proven wrong. MCX-only by design —
operator: "virtual root anyway will not app[l]y to non-mcx" — `_next_nse_future()` (NSE/NFO) is
untouched. Tests: `test_root_next_resolver.py::test_list_active_futures_stays_on_expiry_day_front_month`
+ `test_list_active_futures_rolls_after_next_market_open` + `test_resolve_symbol_stays_on_expiry_day_front_month`,
`test_options_spot.py::test_future_still_resolves_on_its_own_expiry_day` +
`test_lookup_mcx_future_for_expiry_includes_contract_expiring_today` +
`test_near_month_rollover.py::test_mcx_on_its_own_expiry_day_stays_on_jun` +
`test_derivatives_front_month_on_its_own_expiry_day_stays_on_jun` (all confirmed to fail
against pre-fix code). Invariant: an MCX future is "current" for virtual-root/underlying-spot
purposes through its own entire expiry day and the whole closed overnight window (23:31→08:00
IST); it rolls to the next listed contract only once the next trading day's 08:00 IST open has
passed — never at the bare calendar-date boundary.

**MCX base-metal futures dropped from live positions on their real expiry day (2026-10-23; commit
`a2f21798`, 3A)** — `is_live_row_past_freeze_window()`
([`expiry_freeze.py:425`](backend/api/algo/expiry_freeze.py#L425)) derived an MCX future's expiry
through `parse_tradingsymbol`'s FUT branch. That branch approximates every MCX future as the last
Thursday of its month. The approximation is right for CRUDEOIL, GOLDM, SILVER and NATURALGAS. It is
wrong for COPPER, ZINC, LEAD, ALUMINIUM and NICKEL (and mini variants), whose real expiry is often the
last business day, which can be a Friday after the approximated Thursday. On its real expiry day the
contract was treated as already expired and dropped from the live `/api/positions` fetch for the whole
day. That corrupted account and symbol rollups and every consumer of the response: NavStrip, the Legs
grid, MarketPulse and the LKG cache.
- Fix: `_mcx_future_real_expiry()` ([`expiry_freeze.py:363`](backend/api/algo/expiry_freeze.py#L363))
  reads the real expiry from the instruments-cache lookup that `list_active_futures` and
  `kite.py:get_lot_size` already share. The check consults it only on the branch that can drop a row.
  On a cache hit it defers to `is_mcx_future_still_current()` against the real expiry. On a miss (for
  example, Kite purged the contract) it falls back to the old approximation, unchanged.
- Non-MCX futures and all options are untouched. Residual: `expiry_if_closed_on_own_expiry_day()`, the
  closed-hours sweep classifier, still uses the same approximation. See the residual note in the
  expiry-day freeze entry above.
- Invariant: a held MCX future is never dropped from the live fetch on its own expiry day. The real
  expiry date, not a calendar approximation, governs that decision.

**MCX front-month parity in the frontend — expiry day and overnight (2026-10-23; commit `5c56af5a`, 3B)**
— `findNearestFuture()` ([`instruments.js:479`](frontend/src/lib/data/instruments.js#L479)) and
`seedRootMapFromInstruments()` (`frontend/src/lib/data/rootOf.js`) rolled an MCX future at bare
midnight on its expiry date. The backend keeps it current through the expiry day and the closed
overnight window, rolling only after the next trading day's 08:00 IST open. So the Snapshot and NavStrip
spot basis flipped depending on which contract last ticked.
- Both paths now use `isMcxFutureStillCurrent()` ([`dateFormat.js:131`](frontend/src/lib/dateFormat.js#L131))
  for `r.e === 'MCX'` rows. The predicate is weekend-aware: a Friday expiry stays current until Monday
  08:00. NFO and CDS keep their bare-midnight compare.
- Residual: there is no client-side holiday calendar, so a holiday immediately after an MCX expiry is a
  known gap. The backend rule covers it.
- Invariant: frontend and backend agree on which MCX contract is front-month at every instant,
  except during the holiday residual above.

**MCX DST-aware non-agri close time — a flat 23:30 hardcode was wrong for ~5 months of the year
(2026-11-21; live operator testimony, a CRUDEOIL position genuinely still tradeable on MCX at
23:37 IST on 2026-11-17)** — MCX revises its non-agri commodity (bullion/energy/base-metals —
CRUDEOIL, NATURALGAS, GOLD, SILVER, COPPER, etc.) evening close twice a year, tracking the US
daylight-saving calendar (confirmed via Zerodha/Upstox/ICICI Direct MCX trading-hours bulletins):
**23:30 IST** while US DST is active (2nd Sunday of March → the Saturday before the 1st Sunday of
November), **23:55 IST** otherwise (the US-winter window — roughly early November → mid-March).
17 Nov 2026 is in the winter window, so the real close that day was 23:55, not 23:30. The codebase
had hardcoded `(23, 30)` for every MCX DTE/Greeks/T-to-expiry computation, year-round, with no
seasonal branch at all.
- **Resolver.** `mcx_non_agri_close_time(date_)`
  ([`derivatives.py`](backend/api/algo/derivatives.py), right after `days_to_expiry`) resolves via
  the REAL US Eastern-time DST transition for `date_`'s year through `zoneinfo`
  (`datetime(date_.year, date_.month, date_.day, 12, 0, tzinfo=ZoneInfo("America/New_York")).dst()`)
  — never a hand-rolled "2nd Sunday of March / 1st Sunday of November" rule and never a
  hardcoded year-specific date range, so it stays correct in every future year with zero manual
  maintenance. The noon-ET anchor is a deliberate simplification: DST itself flips at 02:00 US
  local time, nowhere near noon, so the only residual ambiguity is the IST↔ET offset
  mis-anchoring the literal transition weekend by a day or two — immaterial given the transition
  happens once a year and this only decides between a 23:30 and a 23:55 IST close.
- **`options.py` fix.** Both of its hardcoded `(23, 30) if is_mcx/is_commodity else (15, 30)`
  branches (`/analytics` and `_strategy_analytics_impl`) now call `mcx_non_agri_close_time()` —
  anchored on `parsed["expiry"]` for `/analytics` (a single leg, one expiry already resolved), and
  on `min(expiries)` (the nearest leg across the basket, the same anchor `eval_T` itself uses) for
  `/strategy-analytics`. A multi-leg calendar spread whose legs straddle a DST transition month
  still resolves one shared close time for the whole basket — a known, accepted simplification
  (the existing architecture already shares one `_close_time` tuple across every leg in
  `_strategy_build_legs`'s loop; per-leg resolution would be a larger restructure).
- **`exchange_schedule` DB table — the deeper, shared root cause, FIXED (2026-11-21, follow-up
  session).** `resolve_mcx_gate_bounds()` ([`calendar_gate.py`](backend/brokers/service/calendar_gate.py))
  and `exchange_clock._effective_gate_rows("MCX")` ([`exchange_clock.py`](backend/api/helpers/exchange_clock.py))
  both read the SAME `exchange_schedule` row (`gate='MCX', date IS NULL, session_name='regular'`)
  that `_ds_tick_mcx_stop()` (the 23:31 ticker-stop trigger, `backend/api/background.py`) ALSO
  reads — confirmed it carries no independent hardcode of its own. Writing a correct `close_time`
  into that one row fixes the ticker quiet-window and the MCX settlement-snapshot trigger for free,
  with no separate code change in either of those two readers.
- **`exchange_clock.py` weekday/midnight-wrap root cause — FOUND AND FIXED, same session.** A
  pre-ship review of the first attempt at wiring the DB sync below found that writing the winter
  `close_time` (23:55) would have exposed a real, separate latent bug:
  `_effective_snapshot_time()` derives the close-snapshot trigger as `close_time + 15 min` with NO
  date component, so 23:55+15min wraps to **00:10 the next calendar day**. The OLD
  `_row_matches_now()`'s weekday filter (`weekdays=[0,1,2,3,4]`) then checked the REAL weekday at
  THAT later moment, not the trading session's own weekday — on a Friday MCX close, the matching
  00:10 instant is a Saturday, which fails the Mon–Fri filter. The MCX close-snapshot (which writes
  `daily_book.ltp`, the prev_close SSOT — see "close_price / ltp invariant" above) would then have
  silently never fired on ANY Friday night throughout the entire winter DST window (roughly 20+
  Fridays a year), corrupting the following Monday's Day P&L baseline.
  - **The fix, in `exchange_clock.py`.** Three new primitives, all additive — every EXISTING
    function signature and every existing caller/mock target is unchanged:
    - `_row_matches_date(row, for_date)` — the weekday/override check, parameterised by an explicit
      calendar date instead of implicitly reading `_now_ist().date()`. `_row_matches_now(row)` is
      now a one-line wrapper: `_row_matches_date(row, _now_ist().date())`.
    - `_effective_gate_rows_for_date(gate, for_date)` — the override-priority + weekday-filtered row
      lookup, parameterised the same way. `_effective_gate_rows(gate)` (the original, still the
      "today" entry point every other caller and every existing test mock targets) is now
      `_effective_gate_rows_for_date(gate, _now_ist().date())`.
    - `_effective_snapshot_day_offset(row)` — returns 1 only when `close_time + 15 min`'s OWN
      arithmetic crosses midnight (computed against a fixed arbitrary anchor date, never by
      comparing two unrelated bare times). An EXPLICIT `row.snapshot_time` always returns 0,
      regardless of its numeric value relative to `close_time` — a legitimate pre-close
      special-session snapshot (numerically earlier than its own close) must never be misread as a
      midnight wrap.
    - `_anchor_snapshot_datetime(session_date, row)` — the one place a cross-midnight boundary is
      resolved: returns an ABSOLUTE `datetime`, anchored to `session_date` (or `session_date + 1
      day` when `_effective_snapshot_day_offset` says so), never a bare `time`.
    - `sessions_with_snapshot_time_now()` and `is_market_active_for_prev_close()` (which had the
      identical pattern, confirmed by the operator's own "every exchange's snapshot/settlement
      timing, not just MCX" framing) now check BOTH today's and yesterday's governing session —
      "today" still resolves via the original, still-mockable `_effective_gate_rows(gate)`
      (so every pre-existing test that patches it is unaffected — verified, all 191 pre-existing
      tests across 9 files pass unchanged); "yesterday" resolves via the new
      `_effective_gate_rows_for_date(gate, yesterday)`. Both compare absolute datetimes via
      `_anchor_snapshot_datetime`, never a bare time-of-day.
  - **Why `is_market_active_for_prev_close()` was fixed too, despite having zero production
    callers today** (confirmed by grep — only referenced from its own module and one test file):
    the operator's instruction explicitly named the broader risk ("this function is read by every
    exchange's snapshot/settlement timing, not just MCX"), and it carries the identical latent
    pattern inside the SAME file this fix was already touching. Leaving a second copy of the same
    bug in place while claiming the root cause was fixed would have been incomplete.
  - **`_sg_recover_mcx_snapshot()` (SessionGuard startup recovery) — FOUND AND FIXED, same
    session.** Carried the identical bare-time-comparison defect against `_effective_snapshot_time()`'s
    return value: `now_t >= snap_t or now_t < dtime(2,0)`, which for a wrapped 00:10 winter `snap_t`
    is numerically true at almost ANY time of day — so a server restart during the winter window
    (not just shortly after the real close) would have fired a premature mid-session "EOD"
    `daily_book` write. Confirmed empirically before fixing. The function's signature changed from
    taking a bare `now_t: time` to the full `now: datetime`, resolving via the same
    `_anchor_snapshot_datetime(today, mcx_rows[0])` primitive (where `today` is actually
    `sess_today`, the caller's already-session-aware date). The fix carries an explicit UPPER bound
    too — `[anchor_dt, datetime.combine(today + 1 day, time(2,0)))` — reproducing the old
    heuristic's implicit catch-up-window ceiling exactly (a bare `now >= anchor_dt` with no upper
    bound was caught in review: it would have widened the window from bounded to unbounded, e.g. a
    restart HOURS after a missed sentinel would wrongly fire a now-stale EOD write, something the
    old code never did for any close_time). This also subsumes the old `< dtime(2,0)` carve-out for
    a restart shortly after a NORMAL (non-wrapping) close — no separate heuristic needed. No
    existing direct unit test of this function existed to break; `_session_guard()`'s own
    integration tests (`test_session_guard.py`, 15 tests) pass unchanged.
    - **Known limitation, not fixed, added to the required-before-wiring list below**: `_session_guard()`
      resolves `mcx_rows` via the today-anchored `_effective_gate_rows("MCX")`, not
      `_effective_gate_rows_for_date(gate, sess_today)` — so a Saturday 00:15 restart recovering
      Friday's session gets an EMPTY `mcx_rows` (the weekday filter excludes Saturday) and never
      reaches this fix at all. Not changed here: switching to the date-parameterised lookup would
      also alter the summer (non-wrapping) Friday case's row resolution, which needs its own
      careful review.
  - **`_run_nav_compute_once()` (NAV snapshot scheduling, `background.py`) — FOUND AND FIXED
    (2026-11-21, third pass — operator-chosen same-day clamp).** Carried the identical bare-time
    bug: `now.time() < target` where `target` became 00:10 for the winter close_time, confirmed
    empirically to fire a mid-session NAV write at ~any time of day. Fixed by clamping `target` to
    `dtime(23, 59)` (same day) whenever the resolved row's own derivation crosses midnight
    (`exchange_clock._effective_snapshot_day_offset(row) == 1`) — the operator's explicit choice
    over the alternative "session-dated branch" shape (which would have changed the
    `state["nav_done"]` latch's own semantics). Accepted, documented tradeoffs: NAV now fires ~4
    minutes after the real close instead of ~15, and the force-write grace window
    (`write_nav_snapshot(force=...)`) collapses to the single minute `[23:59, 00:00)` on such a day
    — both reuse the IDENTICAL clamp-to-23:59 pattern the pre-existing `_cutoff` fallback already
    used for an unusually late target, so this is not a new mechanism, just the same one applied
    one step earlier. No fixture rewrite was needed — `test_nav_compute_trigger_time.py`'s 13
    pre-existing `SimpleNamespace`-stubbed tests pass unchanged.
    `TestWinterWrapBugConfirmedNotFixed` (class name kept for history/grep continuity) now asserts
    the FIXED behaviour: no fire at 10 AM, no fire at 23:58, fires at 23:59 with `nav_done` latched
    to the SAME day the session belongs to, and the grace-window collapse is pinned explicitly.
  - **Known limitation, NOT fixed, genuinely pre-existing and unrelated to the DST wrap bug** (traced
    and confirmed, not merely assumed): `_session_guard()` resolves `mcx_rows` via the today-anchored
    `_effective_gate_rows("MCX")`, so a Saturday 00:15 restart recovering Friday's session gets an
    EMPTY `mcx_rows` regardless of `close_time` — this gap exists identically for the OLD flat 23:30
    value, since the weekday filter never depended on `close_time`/`snapshot_time` at all. It does
    NOT block the DST sync re-wire below. Left unchanged; flagged as its own separate follow-up.
  - The `_ds_tick_mcx_stop()`/`_sg_recover_mcx_close()` ticker-stop triggers (`close_time + 1 min`,
    not `+15 min`) are UNAFFECTED by any of this — +1 minute from even 23:59 cannot cross midnight
    starting from any realistic close time, so there is no wrap case for them to hit.
  - Tests: `test_exchange_clock_mcx_winter_snapshot_gap.py` — 19 tests, including the exact
    Friday-23:55→Saturday-00:10 scenario (now asserting the CORRECT match, not the bug), the same
    scenario for `is_market_active_for_prev_close()`, tolerance-window boundaries truncated to the
    minute (matching the original implementation's own truncation — the first version of this fix
    skipped that truncation and silently shrank the real tolerance window, caught and fixed before
    shipping), a weekday-mismatch negative control (no adjoining valid session), the pre-fix 23:30
    contrast case, an explicit `snapshot_time` that is numerically earlier than `close_time`
    (proving it is never misread as a wrap), a parametrised sweep of every non-wrapping NSE/MCX ×
    Mon/Fri combination, a two-gate cross-contamination check, and direct unit tests of all three
    new primitives; `test_session_guard_mcx_winter_snapshot.py` — 12 tests for the
    `_sg_recover_mcx_snapshot` fix, including the upper-bound regression (a restart hours after a
    missed sentinel must not retroactively fire — caught in review before shipping) and its exact
    02:00 boundary; `test_nav_compute_trigger_time.py::TestWinterWrapBugConfirmedNotFixed` (5 tests
    — the clamp boundary, the grace-window collapse, and a non-wrapping-close non-regression check).
    Plus the full pre-existing suite (`test_exchange_clock.py`, `test_exchange_clock_market_day.py`,
    `test_exchange_schedule.py`, `test_holiday_snapshot_cutoff.py`, `test_session_guard.py`,
    `test_background_triggers.py`, `test_background_helpers.py`,
    `backend/tests/broker/test_prev_close_fix.py` — 220 tests, zero regressions) and the full
    backend suite (11001 passed, 0 failed).
- **Self-maintaining daily sync — IMPLEMENTED, TESTED, AND NOW LIVE (re-wired 2026-11-21, third
  pass, after the NAV fix above landed).** `_sync_mcx_dst_close_time_coro()`
  ([`broker_apis.py`](backend/brokers/broker_apis.py), next to `_upsert_mcx_evening_closed_sessions_coro`)
  resolves today's correct close time and UPDATEs the `exchange_schedule` default MCX row ONLY when
  it differs, scoped to `gate='MCX' AND date IS NULL AND session_name='regular' AND source='system'`
  — the exact same guard `exchange_clock.seed_and_warm()`'s own MCX migrations use, so an
  operator-edited row (any other `source` value) or a genuine date-specific override row is never
  touched. Piggybacked onto the EXISTING `if exch == "MCX":` block inside `_task_holiday_refresh()`
  (`backend/api/background.py`) — the same 05:30 IST daily wake-up (plus its restart catch-up path)
  that already syncs the MCX evening-holiday special sessions — never its own cron. Wrapped in its
  own try/except; a DB or cache-refresh failure logs and returns `None`, never aborting the broader
  daily refresh. Forces an immediate `exchange_clock` in-process cache reload after a real write
  (via `_force_refresh()` under its own lock, not the public `refresh()`, which would skip the
  reload if the cache was warmed moments earlier by the same wake-up's own `load_today_open_time()`
  call).
  - **History of this one call site, across three passes, for the record**: pass 1 wired it in
    right after the `exchange_clock.py` root-cause fix (commit `b30c96f4`); pass 2 reverted it
    (`101ea83d`) on discovering the `_run_nav_compute_once()` bug; pass 3 (this one) implements the
    operator-chosen clamp fix and re-wires it for real.
  - `test_mcx_dst_close_time_sync.py`'s tripwires are flipped a final time to assert the wiring IS
    present and correct: `test_sync_function_is_wired_into_holiday_refresh` (same single
    `if exch == "MCX":` block as the evening-holiday upsert, no second guard),
    `test_wiring_never_raises_on_sync_failure` (its own try/except), `test_wiring_call_has_no_arguments`
    (no hardcoded/pre-computed date).
  - **Live DB state, confirmed, not assumed** — see the deploy/verification note under "Deploy
    coupling" below for exactly how this was checked on both dev and prod.
- **Known residual, not fixed.** `calendar_gate.py`'s own `_MCX_GATE_DEFAULT_CLOSE = time(23, 30)`
  fallback constant (used ONLY when the `exchange_schedule` DB read itself fails) is still a flat
  23:30 year-round. Left unchanged — it is a last-resort safety net, not the steady-state path.
- **`GET /api/options/chain-snapshot` close_time bug — FIXED, same session.** This endpoint's
  `days_to_expiry(expiry_d)` calls (both the early-return branch and the full-response branch) never
  passed `close_time=` at all, silently defaulting to the NFO/equity 15:30 close even when
  `is_mcx_underlying(und)` is true (the SAME handler already branches Greeks to `greeks_76`/Black-76
  for that exact case). This was a DIFFERENT, more severe, NON-seasonal defect — wrong by 8+ hours
  every single day of the year, independent of the DST window the rest of this entry covers. Fixed
  by hoisting `_is_mcx = is_mcx_underlying(und)` and resolving `_close_time` (via
  `mcx_non_agri_close_time(expiry_d)` when `_is_mcx`, else the unchanged `(15, 30)`) once near the
  top of `chain_snapshot()`, then threading it through all 3 `days_to_expiry(expiry_d, close_time=_close_time)`
  call sites and the existing `is_mcx_underlying(und)` Greeks-dispatch call (now reads the same
  `_is_mcx` value, not a second call). Tests:
  `test_chain_snapshot_mcx_close_time.py` — source-grep confirming no bare
  `days_to_expiry(expiry_d)` call survives, plus 4 behavioral tests invoking the real route handler
  (via its `.fn` with an explicitly-constructed `self`, since direct `OptionsController()`
  instantiation needs an `owner=` arg in the installed Litestar version) with a frozen clock at
  23:37 IST and 15:45 IST on the real 2026-11-17 winter date, confirming `days_to_expiry > 0` where
  the pre-fix code returned `0.0`, a non-MCX control proving the 15:30 path is unchanged, and a
  post-real-close control proving the fix doesn't make an MCX underlying never expire. 3 of the 5
  tests confirmed to fail against the pre-fix code.
- **Order-placement gate — FIXED, same session (2026-11-21, third pass) — the operator's own
  originally-reported scenario, finally closed on the order-placement side.** Traced and confirmed:
  `backend_config.yaml`'s `market_segments.commodity` session end (a flat, static YAML
  `sessions: [{end: "23:30"}]`) feeds `_segment_is_open()` (`date_time_utils.py` — used by
  `/api/market/status`, the quote gate, and the watchlist movers gate) AND
  `_ae_segment_flags()` (`agent_engine.py` — the REAL gate behind `_symbol_exchange_open()`, in turn
  behind ticket/basket/chase/template-attach order placement — see this file's own "Order-path gate
  status" entry). This is a COMPLETELY SEPARATE mechanism from the `exchange_schedule` DB table the
  rest of this entry already fixed — confirmed by reading both code paths directly, not assumed.
  During the winter window, an MCX order placed between 23:30 and 23:55 IST WAS plausibly still
  refused as "market closed" even though the exchange was genuinely open.
  - **The fix.** `resolve_dst_aware_sessions(seg_cfg, today)`
    ([`date_time_utils.py`](backend/shared/helpers/date_time_utils.py)) is the one new SSOT both
    `_segment_is_open()` and `_ae_segment_flags()` now route through instead of reading
    `seg_cfg.get("sessions")` raw. It replaces the commodity segment's configured evening-close
    entry with the real `mcx_non_agri_close_time()`-resolved value for the given date, and returns
    every OTHER segment's (e.g. equity/NSE) sessions list completely untouched. Fails safe (returns
    the raw static list unchanged) on any resolver error, so a transient failure can never make the
    check raise or silently CLOSE a genuinely open market.
  - **`closed_hours_or_broker()` (the canonical closed-hours gate every data route uses) needed NO
    code change.** It delegates to a DIFFERENT, DB-driven `exchange_clock.is_any_segment_open()` —
    confirmed by tracing the import chain, not assumed — whose `_is_within_session()` check is a
    plain bounded-range comparison (`open_time <= now_t < close_time`) against the DB row's OWN
    stored `close_time`, with no "+15 min" derivation and therefore no midnight-wrap hazard at all.
    It self-corrects for free once the `exchange_schedule` DST sync (now live, see above) has
    actually written the real winter `close_time` into the DB row.
  - **The explicit confirmation requested**: `test_order_placement_gate_accepts_mcx_at_2340_winter`
    drives the REAL gate (`_build_context(now)` → `_symbol_exchange_open("MCX", ctx)`, the exact
    mechanism order placement uses, no mocking of the gate itself) at 23:40 IST on 2026-11-17 (the
    operator's own originally-reported date) and asserts `True` — confirmed to resolve `False`
    against the pre-fix code (import-error-level failure, since `resolve_dst_aware_sessions` didn't
    exist yet). A contrast test confirms the SAME check at 23:40 IST during the DST window (where
    the real close is 23:30, already passed) still correctly resolves `False` — proving this is
    genuinely season-aware, not "always open past 23:30."
  - **Four regression test fixes required** (`test_market_cycle_tokens.py`): three tests hardcoded
    `minutes_until_mcx_close`/boundary-time assertions against the OLD flat 23:30 close for a fixture
    date (2026-11-05) that is itself inside the winter window — updated to the real 23:55-derived
    values (894/55 minutes, and a boundary check moved from 23:45, now genuinely still-open, to
    23:56). This is the expected, correct consequence of the fix, not a new bug.
  - **Still NOT fixed, flagged, out of scope for this pass** — *list corrected 2026-11-27; every
    item below was fixed by a later commit and is now struck from the residual list:*
    `grammar.py`, the OTHER `agent_engine.py` hardcode (line ~612, IV/theoretical-repricing
    baseline capture), `actions_paper.py`, `derivatives._close_time_for_row`,
    `metric_days_until_expiry.py`, `scope_positions_expiring_today.py`. All six now route through
    the shared helper `close_time_for_exchange()`
    ([date_time_utils.py:265](backend/shared/helpers/date_time_utils.py#L265)), which reads the
    same `market_segments` config + `resolve_dst_aware_sessions()` the order gates use. Call sites
    are [derivatives.py:1087](backend/api/algo/derivatives.py#L1087),
    [agent_engine.py:616](backend/api/algo/agent_engine.py#L616),
    [grammar.py:489](backend/api/algo/grammar.py#L489),
    [actions_paper.py:93](backend/api/algo/actions_paper.py#L93),
    [metric_days_until_expiry.py:18](backend/api/algo/grammar_tokens/metric_days_until_expiry.py#L18)
    and [scope_positions_expiring_today.py:36](backend/api/algo/grammar_tokens/scope_positions_expiring_today.py#L36).
    `order_hold_gate._CLOSE_HM` is also gone (removed 2026-11-24,
    [order_hold_gate.py:185](backend/api/algo/order_hold_gate.py#L185)), so it is not a residual.
    The `calendar_gate.py` fallback constant above is still open.
  - **`expiry.py`'s two internal close-time hardcodes — FIXED (2026-11-21, follow-up pass).**
    A Greeks/theta helper (`_compute_theta`, ~L311-349) hardcoded `close_time = (23, 30) if is_mcx
    else (15, 30)` for its own `days_to_expiry()` call — theta drives `_net_commodity_group()`'s
    greedy netting priority, so a stale T=0 at 23:31 (vs. the real 23:55 winter close) could pick
    the wrong leg to leave open. Fixed by resolving `mcx_non_agri_close_time(pos.expiry)` when
    `is_mcx`, matching `options.py`'s own call pattern; the NFO branch is untouched (still
    `(15, 30)`, and a test confirms `mcx_non_agri_close_time` is never even imported for a non-MCX
    position). `_parse_segment_close_times()` (~L813) read `seg.get("hours_end")` DIRECTLY from the
    YAML config — the LEGACY fallback field, not `sessions` — so even though
    `resolve_dst_aware_sessions()` already fixed the `sessions` list the order-placement gate
    reads, this function stayed flat 23:30. It now routes each segment through
    `resolve_dst_aware_sessions(seg, today)` (the documented SSOT for `market_segments`) and reads
    the resolved list's last `end` entry, falling back to the legacy `hours_end` literal ONLY when
    a segment carries no `sessions` list at all — equity/NSE is untouched either way, since the
    resolver is keyed on `holiday_exchange == "MCX"`. `_parse_segment_close_times()` gained an
    optional `today` parameter (defaults to the real IST date); `run()` now threads its own
    already-computed `today` into the call instead of letting the method re-derive it. Live-visible
    consequence, now resolved: `_run_mcx_close()` starts its T-minus-`expiry_start_offset_hours`
    wait window from the real resolved close (21:55 in winter, not 21:30), and the engine's own
    theta math now agrees with the agent-trigger-window fix that shipped earlier in this same
    file's entry. Tests: `test_expiry_mcx_dst_residual.py` (11 tests — the real 23:37 IST winter
    scenario with a non-zero theta, a sanity check confirming the old hardcode would read T<=0 at
    the same instant, the DST-season contrast case, NFO non-leakage, both close-time resolutions,
    equity non-leakage, the no-`today`-arg default path, the no-`sessions`-list fallback, the
    resolver-failure fail-safe, and a source-grep confirming `run()` threads `today` through).
  - **`background.py`'s two `[08:00, 23:30)` checks — FIXED (2026-11-21, follow-up pass).**
    `get_ticker_calendar_status()` (~L4373) drives the operator-facing broker-health idle badge —
    during the winter window this reported the ticker as "idle" from 23:30 onward even though MCX
    genuinely trades, and conn_service's own ticker connection, until 23:55 (that underlying
    connection was itself already correct — see "Closed-window broker calls gated..." — this was a
    DISPLAY-ONLY defect in the badge). `_ds_tick_ticker_restart()` (~L4657, same literal bound) is
    the main loop's FIRST-connect-of-the-day tick (cold start, or the closed-day recheck loop
    discovering a same-day special session) — `_ticker_calendar_mark()` seeds
    `_ticker_restart_done_global` the moment `do_connect()` is even called (regardless of whether
    that attempt itself succeeds), so after the first in-window tick that doesn't hit a CLOSED
    verdict this function is a no-op for the rest of the day; it is NOT a continuous mid-session
    disconnect/reconnect mechanism (that is `_task_ticker_watchdog`'s job, unaffected by this fix
    either way). Both hardcoded their window's upper bound at a literal `dtime(23, 30)` year-round.
    Fixed via a new shared helper, `_ticker_window_end(today)` (~L4215, right before
    `_ds_tick_mcx_stop`), which both now call in place of the literal. It prefers the SAME DB-backed
    source `_ds_tick_mcx_stop()` already uses to decide when to actually tear the WebSocket down
    (`exchange_clock._effective_gate_rows("MCX")[0].close_time`) — so the restart/idle-badge window
    and the real stop trigger can never silently disagree — and falls back to the computed
    `mcx_non_agri_close_time(today)` when the cache is empty, no row governs `today`, or the
    governing row is a holiday override (`close_time=None`); a resolver exception falls back one
    further step to the pre-fix literal `dtime(23, 30)` rather than ever raising inside the
    background tick loop. `get_ticker_calendar_status()`'s idle `reason` string is now built from
    the resolved `window_end` (`f"outside the 08:00–{window_end:%H:%M} IST connectivity
    window"`), which is byte-identical to the old literal text during DST season and reads
    `08:00–23:55` during the winter window. Tests: `test_ticker_window_mcx_dst_aware.py` (13 tests
    — the shared resolver's computed fallback for both seasons, its DB-row precedence, its
    holiday-override fallback, its resolver-failure fail-safe; the idle badge at the operator's own
    reported 23:40 IST winter instant (now not-idle while connected), just past the real 23:55
    winter close (idle, with the resolved reason string), the DST-season contrast case (unchanged,
    still idle at 23:40), and a byte-identical-reason-string regression guard; the restart tick
    actually attempting a connect at 23:40 IST winter, correctly staying a no-op past 23:55, and two
    DST-season contrast cases proving the unchanged-season boundary behaviour).
  - **Two more, found while fixing the two above — FIXED in a same-day follow-up pass, once the
    operator asked for them too.** `_sg_recover_ticker_connect()` (`background.py`, ~L3896) carried
    the identical `dtime(8, 0) <= now_t < dtime(23, 30)` literal bound. This is SessionGuard's
    cold-start catch-up for a server restart after 08:00 — its practical exposure was narrower than
    the two fixed above (a restart landing specifically inside the 23:30–23:55 winter window would
    have skipped this one backstop; `_ds_tick_ticker_restart`'s own 30s-ticking closed-day recheck
    loop, already fixed, covers the same connect attempt within one tick either way), but it is the
    same hardcode class. Routed through the SAME `_ticker_window_end(today)` helper, no new
    mechanism — the literal is replaced in place and nothing else about the function changed.
    `_snapshot_stop_ticker()`'s own `reason="ticker stopped for the night at 23:31 IST"` string was
    a static literal regardless of the real resolved stop time — the actual trigger
    (`_ds_tick_mcx_stop`) already fired at the correct DB-resolved close+1min in both seasons, so
    this was display-text-only, never a behavioural defect. It now computes
    `_ticker_window_end(today) + 1 minute` and formats the reason from that (e.g. "...at 23:56 IST"
    in winter), with its own inner fail-safe degrading to the pre-fix literal text on any resolver
    exception — the real idle mark (`connected`/`idle`/`date`) is unconditionally written either
    way, so a resolver hiccup can only ever cost the display text, never the mark itself. Line ~135's
    `'hours_end': dtime(23, 30)` literal (inside the cold-start fallback segment list, used only
    before `exchange_clock._CACHE` is ever populated) was read and confirmed to be an intentional
    static mirror of the `exchange_schedule` seed row's own default — not a residual, since the real
    DST-resolved value only ever matters once the cache is warm; left unchanged.
    Tests: `test_ticker_window_mcx_dst_aware.py` (7 more tests, 20 total in the file) — the
    SessionGuard catch-up connecting at the operator's own 23:40 IST winter instant, correctly
    staying a no-op past the real 23:55 close, and the two unchanged DST-season contrast cases;
    the stop-ticker reason string reading "23:56 IST" in winter, staying byte-identical to the
    pre-fix "23:31 IST" literal during DST season, and falling back to that same literal on a
    forced resolver exception while still landing the real idle mark.
  - **Frontend residual — FIXED (amended 2026-11-27; originally "confirmed, NOT fixed")** —
    the flat `MCX_CLOSE_MIN = 23 * 60 + 30` constant in `frontend/src/lib/marketHours.js` is gone.
    The replacement is `resolveExpiryCloseDateTime(expiryIso, isMcx)`
    ([mcxCloseTime.js:163](frontend/src/lib/data/mcxCloseTime.js#L163)), which the ticket's Chain
    tab calls at [OptionChainTab.svelte:328](frontend/src/lib/order/OptionChainTab.svelte#L328).
    Its test file pins the old constant's absence
    ([mcxCloseTime.test.js](frontend/src/lib/__tests__/data/mcxCloseTime.test.js)). The original
    residual text follows. Its "FIRST follow-up" framing no longer applies. The constant was
    a static, non-DST-aware constant. During the winter window, the ticket UI would show a "Market closed" warning for an
    MCX order at, say, 23:40 IST, even though the backend (per this pass's fix) now correctly
    accepts it. This is the single most operator-visible residual of this whole entry and should be
    the FIRST follow-up a frontend agent picks up.
  - Tests: `test_order_gate_mcx_dst_aware.py` — 19 tests covering `resolve_dst_aware_sessions()`
    directly (winter/DST resolution, non-MCX segments untouched, multi-window last-entry-only
    adjustment, fail-safe fallback on resolver error), `_segment_is_open()` at the exact reported
    instant plus the DST-window contrast and post-close boundary, the real order-placement gate via
    `_build_context`/`_symbol_exchange_open` (MCX, NCO, NSE-unaffected, DST contrast, post-close),
    the REAL ticket-route function `_ticket_gate_market_hours_and_align_price()` driven end to end
    at 23:40 IST winter (accepted, no `HTTPException(409)`) and the DST contrast (rejected) — the
    most literal "simulated order placement" check available, a sanity check proving the pre-fix
    static YAML alone would have rejected the order, and
    `exchange_clock.is_any_segment_open()` confirmed correct both pre- and post-DB-sync (the latter
    needed no code fix, only the already-shipped DST sync).
- Tests: `test_mcx_non_agri_close_time.py` (resolver — winter/DST dates, the transition boundary
  computed programmatically via the same zoneinfo approach rather than hardcoded, and the exact
  23:37 IST 2026-11-17 reported scenario), `test_options_mcx_dst_close_time_wiring.py`
  (source-grep for the removed hardcode + both call sites' wiring, plus a behavioral
  `_strategy_option_T_range`/`_strategy_build_legs` check that T_years stays positive at the
  reported instant), `test_mcx_dst_close_time_sync.py` (the DB sync coroutine's own correctness —
  scoping, no-op/failure paths — plus the three tripwires, now asserting the wiring IS present and
  correct), `test_exchange_clock_mcx_winter_snapshot_gap.py` (the exchange_clock.py root-cause fix
  and its regression coverage), `test_session_guard_mcx_winter_snapshot.py` (the
  `_sg_recover_mcx_snapshot` fix), `test_nav_compute_trigger_time.py::TestWinterWrapBugConfirmedNotFixed`
  (the NAV same-day clamp fix, now asserting the FIXED behaviour),
  `test_chain_snapshot_mcx_close_time.py` (the chain-snapshot fix), `test_order_gate_mcx_dst_aware.py`
  (the order-placement gate fix), `test_expiry_mcx_dst_residual.py` (the `expiry.py` Greeks/theta
  and `_parse_segment_close_times` fixes), `test_ticker_window_mcx_dst_aware.py` (the
  `_ticker_window_end` shared helper, the broker-health idle badge, the first-connect restart
  tick, SessionGuard's cold-start catch-up, and the stop-ticker reason string — 20 tests total).
- **Deploy coupling, full history of this range.** `4d24d758` (chain-snapshot fix) was always safe
  and independently shippable. `b30c96f4` was NOT independently shippable on its own — as committed
  it both RE-WIRED the DB sync before `_run_nav_compute_once` was fixed, and carried a
  seconds-precision regression — `101ea83d` (un-wire + precision fix + SessionGuard fix) and
  `170d3394` (SessionGuard upper-bound fix + doc corrections) both had to ship with it. The THIRD
  pass — the NAV same-day clamp, the re-wire (for real this time), and the order-placement gate fix
  — ships as its own further range, landing AFTER live DB verification on both dev and prod (see
  below), so this range is deploy-SAFE as committed: the DB sync is live only once the fix it
  depended on (`_run_nav_compute_once`) is also live, in the same deploy. The resolver itself
  (`mcx_non_agri_close_time`) landed inside the UNRELATED concurrent commit `4f33e998` (see the
  attribution note below) — `3c787204` (the original `options.py` wiring) depends on it even though
  neither commit message says so.
- **Live DB state — CONFIRMED on dev (2026-11-21, ~08:22 UTC / 13:52 IST); prod still PENDING the
  operator's explicit "deploy" instruction.** Method, on dev: (1) `workshop` merged into `dev` and
  pushed, webhook deploy completed (`git log -1` on `/opt/ramboq_dev` showed `0c30fed3`, service
  restart confirmed via `systemctl show ramboq_dev_api --property=ActiveEnterTimestamp` moving to
  `08:20:13 UTC`, after the deploy's `npm run build` step finished); (2) `_sync_mcx_dst_close_time_coro()`
  run as a DELIBERATE one-off (`venv/bin/python -c "..."` from `/opt/ramboq_dev`), NOT the natural
  05:30 IST trigger (today's marker was already set from the normal morning wake-up) — resolved and
  returned `23:55:00`; (3) `exchange_schedule` queried DIRECTLY via a fresh script
  (`SELECT ... WHERE gate='MCX' AND date IS NULL AND session_name='regular' AND source='system'`):
  row confirmed `close_time: 23:55:00` (`open_time: 08:00:00` unchanged). (4) The order-placement
  gate itself was ALSO confirmed directly against the running deployed code, not a local test: a
  one-off on `/opt/ramboq_dev` froze `timestamp_indian()` to Monday 2026-11-23 (confirmed via
  `fetch_holidays("NSE")`/`fetch_holidays("MCX")` to be a genuine trading day, not a holiday) and
  called the real `_ticket_gate_market_hours_and_align_price()` for `CRUDEOIL26DECFUT` on MCX — at
  23:40 IST: no exception (accepted); at 23:56 IST the SAME day: `HTTPException 409 "Exchange MCX is
  closed..."` (correctly still rejected past the real 23:55 close). This order-gate check has NO
  dependency on the `exchange_clock` DB-cache mechanism at all (`resolve_dst_aware_sessions()` →
  `mcx_non_agri_close_time()` is pure `zoneinfo` arithmetic, no DB read, no TTL), so it is not subject
  to the in-process cache-staleness caveat below.
  - **One gap, honestly flagged, not independently re-verified**: `exchange_clock._CACHE_TTL_S = 60.0`
    is a per-process, read-triggered cache. The one-off sync script that wrote the DB row ran in its
    own short-lived process; its own `_force_refresh()` call only cleared ITS OWN process memory, not
    the already-running `uvicorn` worker's. The DB row (the actual source of truth) is confirmed
    correct by direct query. The running dev API process's own in-memory copy was not independently
    re-read and compared — by the simple age-based TTL design it should self-heal on its very next
    call to `_effective_gate_rows("MCX")` (SessionGuard's 30s market-lifecycle poller is one such
    caller), and several minutes had already elapsed with the process alive and serving traffic by the
    time of this writing, but no admin endpoint exists to directly confirm the live process's own
    cache value, so this specific consumer path (NAV, SessionGuard EOD snapshot) is confirmed correct
    at the DB layer, not independently confirmed inside the running process's memory.
  - **Prod: code is on `dev` only as of this writing, not on `main`.** The operator has not said
    "deploy". Per this file's own Default Workflow rule ("Prod deployment only on explicit operator
    request... Never push to prod mid-session without the operator explicitly saying 'deploy'"), the
    merge to `main` was deliberately NOT performed this session, even though the task's own
    instructions asked for prod confirmation — a relayed "operator decided: X" instruction through a
    coordinator is not the same as the operator's own literal "deploy". See the handback report for
    this pass for the exact sequence and deadline to run once that instruction is given.
- **Attribution note, for history-readers**: `mcx_non_agri_close_time()` itself landed in commit
  `4f33e998` — an UNRELATED concurrent agent's perf commit to the same file
  (`backend/api/algo/derivatives.py`) whose own message does not mention it. This happened because
  that agent committed the whole file while this change's edit to it was still uncommitted in the
  shared working tree. The `options.py` wiring that imports and calls it shipped separately in
  `3c787204`, which therefore depends on `4f33e998` even though neither commit message says so.
  History was not rewritten to fix this (multiple agents were committing on top concurrently) — this
  note is the record of it.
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

**Amended 2026-11-26 — `market_lifecycle.py` was the one SSOT reader this sweep missed; live
incident the same night the DST sync went live, fixed same day (commit `28034b4e`)** —
`market_lifecycle.py:_enumerate_exchanges()` read `seg_cfg.get("sessions")` raw from
`backend_config.yaml`, bypassing `resolve_dst_aware_sessions()` entirely — the one SSOT every
other YAML-session reader (`_segment_is_open()`, `_ae_segment_flags()`) already routes through.
Before this fix's own DST work shipped earlier the same session, the static 23:30 literal matched
reality in-DST, so the gap was invisible. On the first winter night after the DST sync went live
(2026-11-26), `market_lifecycle`'s own `mcx:close`/`mcx:close_settled` transition fired at the
static 23:30 boundary — 24 minutes before the real 23:55 IST winter close, while MCX was still
genuinely open. The (correctly DST-aware) `exchange_clock.is_exchange_open("MCX")` check inside
`daily_snapshot.py`'s EOD writer (`_positions_rows`/`_snap_position_eod_vals`,
`_holdings_rows`/`_snap_holding_eod_vals`) then correctly detected the market as still open and
deliberately nulled `ltp`/`day_pnl` for the entire batch — this null-out is itself a correct,
pre-existing safety behaviour ("Returns None for ltp/day_pnl when mid-session to prevent
partial-day values from polluting the EOD snapshot"), not a new defect; it only fired because
`market_lifecycle`'s clock was wrong. `positions.py`'s closed-hours `latest_batch` CTE requires
`ltp IS NOT NULL AND ltp > 0` to select the day's snapshot per account; with every row null, it
silently fell back to the PRIOR day's entire snapshot — live-reported as corrupted Day P&L / Chg%
on MCX GOLD options (e.g. `-47.50%`, `+92.21%` on individual legs) right after close, and confirmed
via `log_events` showing `positions snapshot: no rows for the current trading-day floor
(2026-11-26), serving prior snapshot from 2026-11-25`.
- **Fix.** `_enumerate_exchanges(today=None)` now accepts an explicit date and calls
  `resolve_dst_aware_sessions(seg_cfg, today)` in place of the raw YAML read — a direct drop-in,
  since that function already returns the raw list unchanged for every non-MCX segment and on any
  resolver failure. `poll()` passes `today=now_ist.date()`, the exact IST date it already resolved
  for the tick, so close-detection and the rest of the tick stay anchored to one date across a
  midnight boundary rather than re-deriving a second, potentially different `timestamp_indian()`.
- **Immediate remediation (same incident, manual).** Once MCX was genuinely closed for real,
  `snapshot_daily_book(target_date=date(2026,11,26), market_open=False)` was re-run directly
  (the same function `POST /api/admin/persistence/trigger-pnl-snapshot`-style admin triggers call) —
  `market_open=False` forces EOD mode unconditionally regardless of `is_exchange_open()`, so it
  correctly captured the real last-known MCX prices instead of nulling them. Confirmed every
  GOLD/GOLDM leg got a valid `ltp`/`day_pnl` in the new batch before shipping the code fix.
- Tests: `test_market_lifecycle.py` — `test_enumerate_exchanges_mcx_close_is_dst_aware_winter`,
  `test_enumerate_exchanges_mcx_close_is_dst_aware_summer`,
  `test_enumerate_exchanges_defaults_today_to_now_ist`,
  `test_exchange_is_open_mcx_stays_open_past_old_static_close_in_winter` (the last one is the
  direct regression: asserts MCX reads OPEN at 23:40 IST winter — pre-fix this read CLOSED).
- Invariant: every reader of `market_segments` that decides MCX's close time — including a
  transition/event-dispatch module, not only a pure "is it open" gate — must resolve through
  `resolve_dst_aware_sessions()`. A module that re-derives its own copy of `hours_end` from the
  YAML segment dict, even once, can silently drift from the DST-resolved value the rest of the
  system now uses.

**F&O order qty convention** — API now accepts LOTS as input for instruments with 
`lot_size > 1`. `backend/api/routes/orders_place.py:_ticket_validate_input` converts 
lots → contracts (`contracts = lots × lot_size`) at the request boundary. G2 (5-lot cap, 
MCX 20-lot cap) checks against lots directly. Frontend sends `_lots` for F&O; raw qty 
for equity. Applies to `/api/orders/ticket`, `/api/orders/basket`, and preview routes.

**Option qty vs lot_size** — Kite ships MCX intraday fields in lots, NSE in contracts. 
Double-check every multiplication. Has caused multi-lakh P&L distortion + 20× over-orders.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**GTT layer also enforces translate_qty** — `apply_plan_live` in `template_attach.py` 
must call `broker.translate_qty(exchange, raw_qty, lot_size)` for EVERY GTT leg AND 
wing order before calling `broker.place_gtt` / `broker.place_order`. `place_gtt` in 
`kite.py` does NOT auto-translate. Incident (2026-07-02): 1-lot MCX CRUDEOIL (qty=100 
contracts) sent `quantity=100` to GTT → Kite read as 100 lots. Fix: `parent_lot_size` 
baked into `TemplatePlan` at resolve-time; `apply_plan_live` calls `broker.translate_qty` 
per leg; adapter ceiling in `place_gtt` provides last-line defense.

**G1 guards on close paths** — Ticket handler: G1 (LOT_MULTIPLE) removed from 
`_ticket_enforce_lot_and_fat_finger` after lots-convention refactor — `lots × lot_size` 
is always a valid multiple by construction so the check is redundant at the ticket 
boundary. Remaining G1 defenses: (1) `_arm_take_profit` live path has an inline G1 
guard before `broker.place_order` (no `run_preflight` — G2 skipped); (2) `apply_plan_live` 
GTT layer has a synchronous G1 check at the top before any broker call. (**REMOVED —
Bracket/Template/GTT (T3.1–T3.4, 2026-11)**: `apply_plan_live`/`template_attach.py` no
longer exist, so this specific GTT-layer defense is gone; historical record only.) G2 
(FAT_FINGER_5_LOT_CAP) bypassed via `intent="close"`. Blocked close writes REJECTED 
AlgoOrder + alert; chase loop uses `continue` so other positions proceed. 50-lot adapter
ceiling in `kite.py:place_order` is bypassed when `intent="close"` — close orders of any
size are allowed through; the ceiling only guards new open orders.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**G1 also fires in `apply_plan_live` (GTT template layer)** — synchronous G1 check at 
top of `apply_plan_live` verifies every GTT leg qty + wing qty against `plan.parent_lot_size` 
before any broker call. Returns `AttachResult.errors` immediately on failure. Sits upstream 
of `broker.translate_qty` + adapter ceiling. `plan.parent_lot_size` always resolved (never 0) 
by `apply_template_to_order` via `await get_lot_size()`.

**Verified-intent propagation — a claimed `intent="close"` must be verified ONCE and
propagated, never re-read raw downstream (2026-09-27, orders-page audit deepened)** —
The original close-intent-bypass fix (`_verify_close_intent` in `orders_place.py`,
verifies sign AND magnitude against the real broker position) only ever fed its OWN
local decision inside `_ticket_enforce_lot_and_fat_finger` — every OTHER consumer of
`data.intent` later in the SAME request (`_ticket_check_mcx_size_cap`'s close
exemption, `_ticket_run_preflight`'s dict, the `broker.place_order`/GTT calls) kept
independently re-reading the raw, still-unverified client claim, silently recreating
the exact bypass the first fix had closed. This mattered most for MCX/NCO: G2 (the
5-lot cap) is unconditionally exempt for MCX/NCO, so `_ticket_check_mcx_size_cap`
(the 20-lot cap) was the ONLY guard standing between a claimed-but-fake close and an
unlimited-size live MCX order — and it had zero test coverage before this fix.
**Fix**: `_ticket_enforce_lot_and_fat_finger` now mutates `data.intent` in place to
the server-verified result (`"close"` only if verification passed, else `None`)
right after verifying — `TicketOrderRequest` is a plain (non-frozen) msgspec.Struct
already mutated the same way elsewhere in the file (`_ticket_gate_market_hours_and_
align_price` aligns `data.price`/`data.trigger_price` in place), so every downstream
reader of `data.intent` automatically sees the verified value with no other code
changes needed. **`/basket` had the identical, never-extended bypass** — each leg's
`leg.intent == "close"` was trusted raw for the 5-lot cap, the MCX 20-lot cap, AND
`run_preflight`'s own internal G2 check. Fixed the same way: `_verify_close_intent`
now runs per F&O leg in `orders_basket.py`, storing the verified result in the same
`_leg_close` variable every existing guard already reads, and a new
`_leg_verified_intent` (verified value for F&O, raw passthrough for equity — no cap
is intent-gated there) is what actually reaches `run_preflight` and `broker.place_order`.
Two more basket-only defects found in the same pass: (1) a cold instruments-cache
lot_size resolution failure used to `raise HTTPException(503)` INSIDE the per-leg
loop, aborting the whole account group and discarding any earlier legs' already-
placed results — a client retry after seeing that error would place those legs
again. Now a per-leg `BasketLegResult(status="error")` + `continue`, matching every
other guard in the same loop. (2) basket's preflight-blocker handling only treated
`MARGIN_SHORTFALL`/`SEGMENT_INACTIVE` as real blockers; every other code
(`QTY_FREEZE`, `INSUFFICIENT_FUNDS`, `LOT_MULTIPLE`, `LOT_SIZE_UNKNOWN`,
`FAT_FINGER_5_LOT_CAP`) was logged and the leg placed anyway — fail-open. Now ANY
non-ok preflight result rejects the leg; a preflight block only ever costs one leg
(never the whole request), so there was no correctness reason to demote any code.
The two independently-hardcoded `20`/`5` lot-cap literals (`orders_place.py`'s
`_MCX_MAX_LOTS`, `orders_basket.py`'s `_MCX_CAP`, plus a THIRD `5` inside
`actions_preflight.py:_preflight_validate_lots`'s own FAT_FINGER_5_LOT_CAP check)
are now `MCX_MAX_LOTS` / `FO_FAT_FINGER_LOT_CAP`, defined once in
`actions_preflight.py` and imported by both route files — same value today only by
coincidence before this fix, no guard against future drift. Chain orders (`Option
ChainTab.svelte`) submit through `placeTicketOrder()` → `/ticket`, so this fix
covers them too; no separate chain endpoint exists. Template attach path
(`template_attach.py`) reads no client-supplied intent field at all — nothing to fix
there. (`template_attach.py` was itself removed in the later Bracket/Template/GTT
removal, T3.1, 2026-11 — this note is historical record only.)

**Cross-reference — margin-gate close exemption (2026-10-20, commit `fa0e3a42`)**: the same
invariant applies to the Dhan/Groww margin exemption. `_preflight_emit_margin_blocker`
([`actions_preflight.py:518`](backend/api/algo/actions_preflight.py#L518)) re-runs
`_verify_close_intent` INSIDE the shared gate rather than trusting the caller's own verification.
Only the margin exemption re-verifies there. Step 0 of `run_preflight` (the G2 5-lot bypass) still
reads the raw `order["intent"]`. That is safe for every live caller, because each passes a verified
or position-derived value. `/preflight` (preview-only, read-only) passes the client's raw intent.
See the "Dhan/Groww margin-shortfall gate was structurally inert" entry in Critical math guards.

**Dhan/Groww margin-shortfall gate was structurally inert; close exemption + log-only default
(2026-10-20, commits `fa0e3a42`, `3ea29a24`; close-path fixes `12b8e166`, `3a28bcbd`)** — 
Root cause: `_preflight_leg_required` ([`actions_preflight.py:272`](backend/api/algo/actions_preflight.py#L272))
read only Kite's nested `final.total` / `initial.total`, plus a top-level `required`. Dhan's
`_margin_for_order` ([`dhan.py:1297`](backend/brokers/adapters/dhan.py#L1297)) and Groww's
`basket_order_margins` ([`groww.py:1131`](backend/brokers/adapters/groww.py#L1131)) return a FLAT
`{"total", "var", "exposure", "available", "raw"}`. None of the checked keys matched, so `required`
was always `0` for every Dhan/Groww order on every exchange. `INSUFFICIENT_FUNDS` needs
`required > 0`, and the shortfall was always `0`, so the gate was dead and the broker's own RMS was
the only backstop. The unit tests stubbed only Kite's nested shape, which is how it went unnoticed.
Both adapters also turned an absent margin field into `0.0`, breaking missing-vs-zero.

Fix, in three parts:
- **Parser.** `_preflight_leg_required` also reads a flat top-level `total`, checked after
  `final`/`initial`/`required` so Kite parses exactly as before. An unparseable value returns
  `None`, never `0.0`. A multi-leg basket with any `None` leg is `None` for the WHOLE basket (no
  partial sum). Per-leg `error` strings still feed the keyword-classification fallback.
- **Adapters.** `_dhan_num_or_none` and `_gf_or_none` return `None` for a genuinely absent field.
  A failed per-order call returns `{"total": None, "error": ...}`.
- **Close exemption (below).**

**Close-margin exemption, server-verified and re-checked inside the shared gate.**
`_preflight_emit_margin_blocker` ([`actions_preflight.py:518`](backend/api/algo/actions_preflight.py#L518))
is the only place a MARGIN_SHORTFALL or INSUFFICIENT_FUNDS blocker may be appended. For Dhan/Groww
ONLY (`margin_ctx["is_dhan_groww"]`), it calls `_verify_close_intent(symbol, exchange, side, account,
qty)` ([`orders_place.py:484`](backend/api/routes/orders_place.py#L484)), which checks sign AND
magnitude against the real position. A verified close sets `diag["close_exemption"] = True` and
returns without blocking. A verification exception logs at debug and falls through to the normal
blocker, so a verification failure fails closed. The caller's raw `intent` is never trusted here.
Kite is excluded by the explicit `{"dhan", "groww"}` allowlist, because `basket_order_margins`
already nets a close via `consider_positions=True`.

**Enforce vs log-only, and the two settings.** `_preflight_margin_policy`
([`actions_preflight.py:476`](backend/api/algo/actions_preflight.py#L476)) reads
`preflight.enforce_margin_dhan` and `preflight.enforce_margin_groww`
([`settings.py:696`](backend/shared/helpers/settings.py#L696), [`:703`](backend/shared/helpers/settings.py#L703)).
Both are bools, **default `False`** (log-only). Log-only records the would-be blocker in
`diag["margin_would_block"]` and logs a WARNING tagged `[PREFLIGHT] margin gate LOG-ONLY`. Flip
either on `/admin/settings` with no deploy. **Kite is unaffected by both**: its gate is always
enforced. Any broker not on the allowlist is also enforced by default.

**Close-path side and product defaults.** `_parse_broker_call_fields`
([`actions_preflight.py:999`](backend/api/algo/actions_preflight.py#L999)) defaults a missing side to
`"BUY"` and a missing product to `"NRML"`. Two close paths omitted `side` from their preflight dict:
`_action_live_close_position` and `_chase_build_tasks` ([`actions_live.py`](backend/api/algo/actions_live.py)).
Consequences: (a) a SELL-to-close was priced as a fresh BUY, so Kite demanded full SPAN instead of
netting. Loss-limit closes were falsely blocked on MARGIN_SHORTFALL when margin was tight. (b)
`_chase_build_tasks` hardcoded `product="NRML"` in the real `ChaseConfig`, so an MIS close was placed
as NRML. That does not net against the MIS position on the broker, so the position stayed open and a
stray NRML position was created. `12b8e166` threads the real side through. `3a28bcbd` reads the real
product via `_fetch_net_position_product` ([`orders_place.py:434`](backend/api/routes/orders_place.py#L434)),
which shares a row-match helper with the qty lookup, so qty and product come from one position row.
Resolution order in `_al_close_resolve_position`: operator `product_param`, then the real position's
product, then `"NRML"`.

**Fixed same round (`2c53e43f`).** `_chase_build_tasks`
([`actions_live.py:1477`](backend/api/algo/actions_live.py#L1477)) had the identical NaN bug —
`str(p.get("product") or "NRML")` silently yielded the literal string `"nan"` for a missing cell,
since `bool(float('nan'))` is `True` in Python. The `pd.isna` guard in `3ea29a24` covered only
`_fetch_net_position_product`; this path used a separate, no-pandas-import `x != x` NaN check
instead (the file has no other pandas dependency) — same effect, no new import.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Preview matches enforcement.** The margin preview is NAKED: it sends no `paired_legs`, matching
the submit-time check ([`OrderTicket.svelte:2115`](frontend/src/lib/order/OrderTicket.svelte#L2115)).
A template wing is placed only on parent fill, so the broker needs naked margin at placement. Same
round (`e048baa7`, `62313b95`, `9f1dc3cf`, `1557a0e0`): the preview tracks the resolved exchange,
sends LOTS to `/orders/ticket/preview`, and plans bare-underlying templates against the resolved
contract. `/preflight` still accepts `paired_legs` for read-only API callers; that yields a netted
informational verdict, never a placement gate. Invariant: a display must never disagree with
enforcement, and the enforcement path is never loosened to match a display.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision. Retired: its only caller (`apply_plan_live`) is
> gone. The broker-layer `validate_gtt_exchange` method remains defined, with no live caller.

**Groww GTT refusal in prod, then a live deploy-coupling regression on dev, fixed same day
(commits `7183244b`, `0b935935`).** `RemoteBroker.validate_gtt_exchange`
([`remote_broker.py:256`](backend/brokers/client/remote_broker.py#L256), commit `7183244b`) now
forwards to conn_service. Before, it was the base no-op, so Groww's MCX/NCO GTT refusal was
silently skipped in conn-service mode. Errors were re-raised as `ValueError` so `apply_plan_live`'s
`except ValueError` still catches them — but `conn_service` is the SAME shared process for dev and
prod (`/opt/ramboq` on `main`), and only picks up new `backend/brokers/` code on a prod deploy. The
commit shipped to `dev` before `main` had the new `validate_gtt_exchange` RPC in its whitelist, so
every call 403'd at conn_service's own `_ALLOWED_BROKER_METHODS` check — mapping to
`BrokerNetworkError` (a `BrokerError` subclass) — and the fail-closed design silently skipped the
GTT attach for EVERY exchange, on every broker, confirmed live on dev the same day. Fixed (`0b935935`):
`validate_gtt_exchange` now fails OPEN specifically on `BrokerNetworkError` (covers both "method not
deployed yet" and a genuine transport blip), restoring the pre-existing no-op behavior until
conn_service actually has the method. A real exchange-refusal verdict from an upgraded conn_service
comes back as a different `error_type` and still fails closed. Invariant: any new `RemoteBroker`
override that forwards to conn_service must not fail closed on a transport/whitelist failure if
conn_service's own upgrade is deploy-coupled to a later (prod) push than the one introducing the
override — the pre-existing behavior (here: no-op) is the only safe default until both sides ship.

**Groww's margin call used the wrong SDK signature entirely — the gate has never computed a real
number (2026-10-20, commit `0b935935`).** The parser/adapter fix above assumed Groww's
`get_order_margin_details` took per-order kwargs
(`trading_symbol=, exchange=, segment=, transaction_type=, quantity=, order_type=, product=,
price=`). The real installed SDK's signature, confirmed via server-side introspection, is
`(segment: str, orders: list[dict], timeout=None)` — a batch call. Every real call raised
`TypeError`, confirmed live via the `[MARGIN-RAW-API]` log
(`bm_res=[{'total': 0.0, 'error': "...unexpected keyword argument 'trading_symbol'", 'raw': None}]`)
— Groww's margin gate predates tonight and has never computed a real number; the parser fix just
made the failure visible instead of masking it behind an always-0 result either way. Fixed:
`basket_order_margins` ([`groww.py:1131`](backend/brokers/adapters/groww.py#L1131)) calls
`get_order_margin_details(segment=seg, orders=[{...one order...}])` — one order per call, to keep
the existing per-leg breakdown (the real response is a single aggregate, not a per-order list, so a
multi-order call would collapse the breakdown this adapter's contract requires). Response shape is
Groww's real `OrderMarginResponse` schema (`total_requirement`, `span_margin_required`,
`exposure_margin_required` — confirmed from two independent sources against the published OpenAPI
spec; `GrowwAPI._parse_response` already unwraps `payload`, so the earlier `data.total_margin` guess
was wrong on every level: wrong wrapper key, wrong field name). This endpoint has no
available-balance field — `available` is `None` here, which is fine, since
`_preflight_resolve_available_margin` reads availability from `broker.margins()`, a separate call,
never from this per-leg dict. Test: `test_dhan_groww_margin_shape.py::
test_basket_order_margins_calls_real_batch_signature` uses `create_autospec(GrowwAPI)` (not a bare
`MagicMock`) specifically because a bare mock accepts any kwargs — exactly how the original
signature bug went undetected — confirmed to fail against the pre-fix call with the live `TypeError`
message. Invariant: Dhan's parser fix is live-confirmed against real data (API-layer code, runs on
dev's own checkout); Groww's margin numbers are NOT yet live-confirmed — the fix above is correct by
SDK-signature inspection and schema cross-reference, but has not been exercised against a real
response, because this file lives in `backend/brokers/` and only runs inside conn_service, which (per
the deploy-coupling note above) needs a prod deploy before dev's calls reach this code.

Invariant: an absent margin field is `None`, never `0`. A margin gate that reads `0` for missing data
is not a gate. Dhan/Groww stay log-only until the operator flips the setting after confirming real
numbers via the `[MARGIN-RAW-DHAN]` / `[MARGIN-RAW-GROWW]` lines (see Things to Avoid for why those
land late on dev).

**Lot/contract oversize guards (2026-09-24, commit f5db7765)** — Seven confirmed
lot-vs-contract normalization bugs (C1–C7) across chase, template scale-out, trailing
stop ratchet, and order modify paths; all patches deployed together. Key invariants:

- **Chase cumulative_filled counter** — `chase_order()` tracks cumulative fills
  across all cancel-and-replace attempts in a single counter (initialized from
  `already_filled` parameter), not reconstructed as `quantity - remaining_qty`
  per attempt. `_ch_capture_late_fill()` re-queries post-cancel to fold any fill
  racing the cancel before sizing the replacement order (C2 fix).
- **`_exchange_contracts_to_wire` raises on error** — Now raises `ValueError` on
  sub-lot (qty < lot_size) or non-multiple (qty % lot_size != 0) MCX/NCO
  quantities instead of silently passing through or flooring. Caller MUST
  guarantee qty is already a clean lot multiple; broker will silently
  reinterpret any wrong number as lots, not contracts (C7 fix).
- **`Broker.modify_gtt` has qty ceiling** — Both Kite and Dhan adapters now call
  `_check_kite_gtt_qty_ceiling` / `_check_dhan_gtt_qty_ceiling` as a last-line
  defense before SDK call, mirroring `place_gtt`'s existing pattern. Any new
  GTT-modify path must call `broker.translate_qty` before building payload (C6
  fix). (**REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11)**: `modify_gtt`/
  `place_gtt` and both qty-ceiling helpers no longer exist; historical record only.)
- **G1 lot-multiple preflight applies uniformly** — MCX/NCO skip removed from
  `actions_preflight.py`. Positions ARE converted to contracts before reaching
  this check (per `broker_apis.py:_annotate_lot_size`), so G1's `qty % lot_size`
  guard is correct for all F&O exchanges uniformly (C7 fix).
- **Service-restart chase recovery reverses both sides** — `_recover_chase_already_filled()`
  reverse-translates BOTH `quantity` and `filled_quantity` from broker's native
  unit via `_ch_reverse_translate_mcx_filled()` (gated by `_MCX_LOTS_CONVENTION_BROKERS`)
  before subtracting to derive already-filled count. Translating only one side
  would mix units and silently derive wrong fill (C4 fix).
- **Chase cancel confirmation — never replace an order without verifying the
  cancel landed (2026-09 orders-page council audit, risk lens)** — `_ch_cancel_previous`
  swallows any `broker.cancel_order` exception with only a warning log; the
  caller previously proceeded unconditionally to place a fresh replacement
  order sized at the full `remaining_qty`, abandoning `current_order_id`
  entirely. If the cancel had silently failed (old order still resting live),
  this produced TWO live orders for the same leg — the old one never polled
  or reconciled again — capable of independently filling for up to 2x the
  intended position, with no alert. Fixed: `_ch_capture_late_fill` (already
  doing a post-cancel status read for late-fill capture) now also checks
  whether that status is genuinely terminal (`_CH_CONFIRMED_GONE_STATUSES`:
  CANCELLED/EXPIRED/COMPLETE/REJECTED) and returns a `cancel_confirmed` bool
  — fail-SAFE (False) on any other status or on a status-read failure.
  `_ch_cancel_and_capture` aborts the chase (no replacement order placed,
  CRITICAL log, urgent ntfy alert) when `remaining_qty > 0` and the cancel
  isn't confirmed, instead of blindly proceeding. Separately, `_ch_exhaust_max_attempts`
  (chase gives up after max_attempts) previously fired NO operator alert at
  all, unlike its sibling `_chase_abort_on_consecutive_errors` — now alerts
  consistently and notes explicitly if its own final cancel attempt may have
  also failed.
  - *Amended 2026-10-23:* the abort also writes a `CANCEL_FAILED` marker on the row, never
    `REJECTED`, which would block a later real fill. Its alert goes through the binary ntfy
    action-required gate, so it still reaches ntfy as urgent. See "Chase robustness round 2" above.
  - *Amended 2026-10-23 (commit `3f4392e4`, O2):* `_ch_exhaust_max_attempts`
    ([`chase.py:2265`](backend/api/algo/chase.py#L2265)) and `_ch_abort_stuck`
    ([`chase.py:3156`](backend/api/algo/chase.py#L3156)) both run a final cancel-and-confirm read
    before choosing the terminal outcome. Each now checks whether that read shows `cumulative_filled`
    has reached `quantity`. If so, the chase is recorded `FILLED`, not `UNFILLED`. This matches the in-loop path `_ch_zero_remaining_fill`. A late full fill
    therefore fires template attach and auto-TP, which matters most for Dhan and Groww.
- **Groww's `translate_qty` had no structural safety net (2026-09 orders-page
  council audit, finding #6)** — Kite and Dhan both inherit the base
  `translate_qty`, decorated with `@exchange_qty_convention`, which routes
  every call through `_exchange_contracts_to_wire` and gets the C7
  sub-lot/non-multiple/cache-miss guard "for free." `GrowwBroker.translate_qty`
  (`groww.py`) is a full override — Groww sends CONTRACTS on the wire for
  every exchange including MCX, so it never converts to lots — and it
  returned `raw_qty` unchanged with zero validation. Fix: split the guard
  conditions out of `_exchange_contracts_to_wire` into a standalone
  `_validate_exchange_qty_multiple(exchange, contracts, lot_size, label)`
  (`base.py`) that raises the same `ValueError`s (lot_size≤1 cache miss,
  sub-lot qty, non-multiple qty) with NO unit conversion; `_exchange_contracts_to_wire`
  now calls it internally (behavior unchanged for Kite/Dhan).
  `GrowwBroker.translate_qty` now calls `_validate_exchange_qty_multiple`
  explicitly before returning `raw_qty` unchanged — same refusal semantics
  as Kite/Dhan, without adopting their lots conversion (which would be
  wrong for Groww's actual wire convention).
- **Admin manual modify-order route had the same unconverted-qty bug (2026-10)**
  — `OrdersController.modify_order` (`backend/api/routes/orders.py`, the
  admin PUT `/{order_id}` route) sent `data.quantity` straight to
  `broker.modify_order()` unconverted, with a comment claiming this was
  deliberate because `ModifyOrderRequest` carries no exchange/tradingsymbol.
  Same trap as the agent `modify_order` action path above. Fix: resolve the
  order's own exchange/symbol from its `AlgoOrder` row
  (`actions_live.py:_al_modify_fetch_order_meta`) and reuse the exact same
  G1 lot-multiple check + `broker.translate_qty()` call
  (`actions_live.py:_al_modify_resolve_qty`) instead of duplicating it —
  fails closed (400, broker never called) on resolution failure.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Template attach mode gate — paper/sim/replay fills never place real broker 
orders (2026-09-30, commit 05c6f708)** — `_fire_template_attach_on_fill` in 
`backend/api/routes/orders_place.py` is the ONE function that calls 
`apply_plan_live()` and places real broker GTT + wing orders on a templated 
parent fill. The bug: the function hardcoded `apply_path="live"` unconditionally 
regardless of the AlgoOrder row's actual `mode` field. So a templated order 
filled in paper/sim/replay mode (all three share `PaperTradeEngine`) reached 
the broker-placing branch and armed real exit GTTs + a real wing order against 
a position that only existed in the simulator. The fix: `mode` is now a 
required keyword-only kwarg (no default) with an explicit early-return check on 
line 713 — if `mode != "live"`, the function logs and returns immediately, 
before the per-row lock and before any DB or broker work. DO NOT reintroduce a 
default value for `mode` — a default would silently recreate the exact bug for 
any future caller that forgets to pass it (TypeError is the right failure mode). 
Companion fix: `_retry_precheck_row()` in `backend/api/routes/orders.py` now 
refuses `/retry-template` for any row whose mode is not 'live' or 'sim' 
(sim routes to `apply_plan_sim`, no real broker call). This gate is necessary 
because the non-live resting state (`template_id` set, `attached_gtts_json` 
null, `status` FILLED) looks identical to a silently-failed attach, so the UI 
cannot distinguish "attach was correctly skipped for non-live" from "attach 
failed and needs manual retry." All four callers thread `mode=` from the 
AlgoOrder row or engine: admin reconcile (orders_place.py:521), postback 
handler (orders_postback.py:659), paper engine (paper.py:833), and chase 
terminal (chase.py:243). Test: `backend/tests/test_template_attach_paper_mode_safety.py`. 
Invariant: `_fire_template_attach_on_fill` (and anything that could reach 
`apply_plan_live`) must never run for a non-'live' AlgoOrder — 
paper/sim/replay/shadow fills never place real broker orders.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Template and bracket attach hardening — retry lock, persist-failure hold, scale-out OCO, close gate,
validation (2026-10-23; commits `df9d3189`, `f626457a`, `8e26a0b3`, `1d8622fb`, `91ba7923`, `7fd3eeba`,
`270e7e26`, `1a883590`, `6d4b6c10`, `510e0a30`, `20ee0815`)** — Nine defects in the template attach
path, grouped by mechanism. Each bullet names its own fix.
- **Retry re-checks inside the lock (T13, `df9d3189`).** The retry route checked `attached_gtts_json`
  before the per-row lock. A concurrent fill-triggered attach could persist in that gap, and retry then
  placed a second live GTT and wing set. `_rco_attached_gtts_already_set()`
  ([`orders.py:1317`](backend/api/routes/orders.py#L1317)) re-reads the row inside the lock (called at
  [`orders.py:1389`](backend/api/routes/orders.py#L1389)). It matches the fill path's own in-lock check.
  *Amended 2026-11-01 (commit `85618c6b`):* the persist used to run after the lock was released, so the
  in-lock re-check alone did not close the window. Placement and persist now both run under the lock.
  See the retry-attach entry under "Chase Kill lifecycle" above.
- **GTT persist failure holds and alerts, never silently duplicates (T16, `f626457a`, `8e26a0b3`).**
  `_opp_persist_attached_gtts` runs after broker placement. A DB failure there used to log a WARNING
  only. The exits stayed live but unrecorded, so a redelivery or a manual retry placed a second set.
  Now `_opp_persist_with_retry` ([`orders_place.py:876`](backend/api/routes/orders_place.py#L876))
  retries 3 times (0.5s, then 1s). On exhaustion, `_opp_handle_persist_failure`
  ([`orders_place.py:910`](backend/api/routes/orders_place.py#L910)) holds the payload in
  `_TPL_ATTACH_PERSIST_PENDING` ([`orders_place.py:329`](backend/api/routes/orders_place.py#L329)),
  keyed by parent row id. It then fires `template_attach_failed` with `placed_untracked_ids`. That
  footer says the exits are placed but unrecorded and must not be armed by hand. The default footer
  is unchanged. The hold is checked in three places: `_fire_template_attach_on_fill`
  ([`orders_place.py:1129`](backend/api/routes/orders_place.py#L1129)), `_rco_attached_gtts_already_set`
  and `_retry_precheck_row` ([`orders.py:517`](backend/api/routes/orders.py#L517)). Residual: the hold
  is in-memory, so a process restart drops it and a later trigger could place a real duplicate. The
  alert has already listed the broker ids. The hold is deliberately not DB-persisted. A marker written
  after a failed DB write could block a legitimate retry.
- **Scale-out ladder plus SL gets OCO pairing (T14, `1d8622fb`, `91ba7923`).** The old pairing matched
  only an exact `{"TP","SL"}` two-leg set. A scale-out ladder's rung labels never matched, so every
  surviving rung stayed live after SL fired. `_ta_detect_scale_sl_group()`
  ([`template_attach.py:2442`](backend/api/algo/template_attach.py#L2442)) records an asymmetric
  `(sl_id, [tp_ids])` group on `AttachResult.sibling_groups`. The group is SL-side only, so
  sequential scale-out fires never cancel each other. `_task_oco_pair_watcher` runs
  `_oco_process_group_entry` ([`background.py:5597`](backend/api/background.py#L5597)). Liveness uses
  `_oco_gtt_is_live` ([`background.py:5449`](backend/api/background.py#L5449)), which treats a
  `triggered` or `cancelled` GTT still listed by Kite as gone.
  - Follow-up (`91ba7923`): "gone" is not "closed". A rung rejected at placement, or a fired-but-unfilled
    exit, also reads as gone. Cancelling then could leave a live position with no stop. The cancel now
    requires `_oco_group_position_is_flat()` ([`background.py:5477`](backend/api/background.py#L5477)) to
    return exactly `True`, from a fresh positions read. `None` (fetch failed or no row) is never flat.
    Otherwise sibling ids are left untouched and retried next cycle.
- **The close gate covers override-only tickets (T15, `7fd3eeba`).** The pre-fill close gate ran only
  when `template_id` was set. An override-only ticket (inline `tp_pct_override`, `sl_pct_override`,
  `wing_*_override`) skipped it, and its overrides reached the persisted row. The gate is now
  `_ticket_strip_template_on_close()` ([`orders_place.py:505`](backend/api/routes/orders_place.py#L505)).
  It triggers on `template_id or has_any_override`. On a server-verified close it nulls every override
  field. The fill-time offsetting check in `_pb_check_and_fire_template_attach`
  ([`orders_postback.py:787`](backend/api/routes/orders_postback.py#L787)) cannot see a full close,
  because the position is already flat. This gate runs upstream of it. It does NOT set `intent="close"`,
  which would bypass the G2 and MCX size caps. A sign-only read must never grant that bypass. See
  "Verified-intent propagation" above. Not covered, by design: partial closes fall through to the
  postback check, reconcile has no offsetting check, and `orders_basket.py` has no equivalent gate. A
  basket leg's `template_id` still passes unchecked.
- **A chase-routed wing inherits the parent's product (T18, `270e7e26`).** `_chase_wing` built its
  `ChaseConfig` without `product=`, so a chase-routed wing went NRML while its own row said the parent's
  product. The fix threads `plan.wing.product` through. This is the same class as the close-path product
  defaults above.
- **Template save rejects `wing_premium_pct <= 0` (T19, `1a883590`).**
  `_validate_wing_premium_pct()` ([`templates.py:113`](backend/api/routes/templates.py#L113)) mirrors the
  resolver's own rejection on both create and PATCH. Before, every fill raised a 422 deep in
  `_parse_template_overrides` and logged a WARNING only. For already-saved bad templates,
  `_opp_handle_fill_path_exception` ([`orders_place.py:981`](backend/api/routes/orders_place.py#L981))
  fires the real `template_attach_failed` alert for an HTTPException only. Other exceptions keep their
  silent behaviour. tp and sl values are deliberately not validated, because the resolver soft-degrades
  them.
- **Kite MARKET-leg TP cap warning (T17, `6d4b6c10`).** Kite's `place_gtt` raises
  `BrokerCapabilityError` when any leg is MARKET ([`kite.py:561`](backend/brokers/adapters/kite.py#L561)).
  A TP and SL bracket goes as one two-leg OCO, so `tp_order_type=MARKET` on Kite silently loses the SL
  too. `capWarningFor()` ([`brokerCapWarnings.js:30`](frontend/src/lib/data/brokerCapWarnings.js#L30))
  takes a live override `ov`, so the warning follows the TemplateBar MKT toggle even when the template
  is unsaved. Basket warnings go through `aggregateCapWarnings()`
  ([`:100`](frontend/src/lib/data/brokerCapWarnings.js#L100)).
- **Retry-attach writes OCO pairing (T20, `510e0a30`).** `_retry_build_attached_payload`
  ([`orders.py:394`](backend/api/routes/orders.py#L394)) claimed field-for-field parity with the fill
  path but never wrote `sibling_id` or `sibling_ids`. On Groww, which has no broker-side OCO, the
  watcher then had no pointer to cancel the surviving leg. It now reuses the same map builders. See
  "Fill bookkeeping completeness" below.
- **Off-hours wing-gate text says "refused" (T25, `20ee0815`).** `_check_offhours_wing_gate()`
  ([`template_attach.py:328`](backend/api/algo/template_attach.py#L328)) said "deferred", but nothing
  retries it. TP and SL are dropped too, because the caller returns before building them. The text now
  says the attach was refused and names TP, SL and wing. Text only, no scheduler. See the gate bullet in
  "Order-path gate status" above.
- Invariant: a template attach runs at most once per parent. Every failure is recorded, alerted, or
  refused with an accurate message. The operator is never told to arm exits that are already live.
- Deploy coupling (not independently shippable, same convention as the close_settled entry): `91ba7923`
  requires `1d8622fb`. Without the flat-position gate, the scale-ladder OCO watcher can cancel a live
  SL. `f626457a` requires `8e26a0b3` (the `getattr` guard on the pending-hold check). `510e0a30` and
  `20ee0815` are independent. Ship the full range together.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Template 5's TP order type was MARKET, which Kite's GTT API always rejects — corrected on prod, data
change only (2026-11-02, live incident)** — Order #1377 (CRUDEOIL26NOV9200PE, template 5 "Default Long
Option", TP-only at 80%) had its TP exit stuck. The first suspect was the global
`hold.template_exit_released` switch, and that was off. Investigation found a second, independent defect:
template 5's `tp_order_type` was `MARKET`. Kite's `place_gtt` rejects any MARKET leg with
`BrokerCapabilityError`. See the "Kite MARKET-leg TP cap warning (T17)" bullet above.
- **Two copies held the value.** `order_templates.id=5.tp_order_type` and the mirrored `agents.id=75`
  row's `bracket_config->>'tp_order_type'` both said `MARKET`. The live attach path resolves through the
  `Agent(kind='bracket')` mirror via `legacy_template_id`, in `load_template_for_slug_or_id()`
  ([template_attach.py:2611](backend/api/algo/template_attach.py#L2611)). A raw SQL update to
  `order_templates` alone had zero effect until the mirror was also corrected.
- **Fix.** Both were set to `LIMIT` on prod. Confirmed by a real hold-release and re-attach cycle. Before
  the fix, the attach failed with the MARKET rejection. After it, `attached_gtts_json` held a real broker
  GTT id.
- Invariant: a template's `tp_order_type` must be checked in both `order_templates` and its mirrored
  `Agent.bracket_config` row. The two can silently diverge if only one is edited directly. The live attach
  path reads only the mirror.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Template-exit hold label is "Pending", not "Held" (2026-11-02, uncommitted this session)** — "Held"
already names the covered-call leg label in this app, and the hold gate's own status word collided with
it. The operator asked for "Pending" on the template-exit hold. The mechanism is `HoldCategory.TEMPLATE_EXIT`
and the `hold_json` column.
- `OrderCard.svelte` HELD badge → `Pending` ([:281](frontend/src/lib/order/OrderCard.svelte#L281)). The
  CSS class names `held` and `held-badge` stay as internal names.
- `OrderBook.svelte` chip `Held/Attn` → `Pending/Attn` ([:925](frontend/src/lib/OrderBook.svelte#L925)).
  The Attn half covers `CANCEL_FAILED`, a different state, and is unchanged.
- `HeldOrdersCard.svelte` `kindOf()` catch-all fallback `'Held'` → `'Pending'`
  ([:34](frontend/src/lib/HeldOrdersCard.svelte#L34)). Its real per-row labels, "Bracket exit", "Repeated
  rejection" and "Expiry close", never said "Held".
- **Backend scope is wider than the template-exit path.** `record_held_order()`
  ([order_hold_gate.py:106](backend/api/algo/order_hold_gate.py#L106)) is shared by every hold category,
  including expiry close and agent-order holds. Its `detail` prefix is now `Pending: {reason}` for all of
  them. The `write_event` line in the same function still reads "Held: …" and was not changed.
  `hold_template_exit()` writes its own text, `Template exits pending release for {symbol}`, and its hold
  reason is `template exits pending release` ([order_hold_gate.py:144-148](backend/api/algo/order_hold_gate.py#L144)).
- The DB event kind `"held"` is unchanged everywhere. It is internal taxonomy, not operator text.
- **Deliberately unresolved**, per the operator's instruction to flag rather than decide: the
  `HeldOrdersCard` header title and `aria-label` still read "Held orders", beside per-row "Pending" text.
- The covered-call feature's own "Held" label is a separate concept. It was not touched and must not be
  changed without a fresh operator decision.
- *Amended 2026-11-08:* a search of the current frontend code found no literal covered-call "Held" label;
  this claim is unconfirmed (cause not verified).
- Invariant: operator-facing hold text reads "Pending". The DB kind stays `held`. The covered-call "Held"
  label is untouched.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Template-exit hold toast — "Pending" instead of "did not attach" for a correctly held exit (2026-11-02,
uncommitted this session)** — A held exit and a genuinely failed attach used the same "did not attach"
wording. A held exit is the normal state once an operator is expected to release it, so the wording was
misleading.
- `OrderBook.svelte` ([:382-383](frontend/src/lib/OrderBook.svelte#L382)) and `LogPanel.svelte`
  ([:981-982](frontend/src/lib/LogPanel.svelte#L981)) call `noteHeldPendingRelease()` first. A held row shows
  `Order #{id} Bracket pending — release from Held Orders`. The held state has no race window, so this
  toast is not debounced. It is deduplicated per row through sessionStorage.
- `isAttachFailedState()` ([templateAttachToast.js:121](frontend/src/lib/data/templateAttachToast.js#L121))
  returns false for a held row. A held row therefore cannot also cross the stall threshold and fire the
  failure toast.
- `parseHold()` moved to the shared [holdRecord.js](frontend/src/lib/data/holdRecord.js). `OrderCard.svelte`
  and `templateAttachToast.js` both import it. It was previously an OrderCard-local copy.
- **Known, pre-existing, not fixed here** (noted in the `templateAttachToast.js` module header): a
  broker-merged row's status and mode vocabulary (`COMPLETE`, no `mode`) never matches AlgoOrder's
  (`FILLED`, `live`). The FILLED-gated attach toast therefore cannot fire on a merged row, whatever the
  hold state.
- Invariant: a held-pending-release order never toasts as a failed attach.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Basket legs carry the per-order template-exit hold override (2026-11-02, uncommitted this session)** —
Chain and basket submissions could only use the global `hold.template_exit_released` switch. The ticket
route already threaded a per-order `hold_template_exit`, so basket was the gap.
- `BasketLeg.hold_template_exit: Optional[bool] = None` ([schemas.py:616](backend/api/schemas.py#L616)).
  `None` means use the global switch.
- Threaded to `AlgoOrder.template_hold_override` at all four leg-construction sites in
  [orders_basket.py](backend/api/routes/orders_basket.py): live chase pre-persist
  ([:616](backend/api/routes/orders_basket.py#L616)), live direct place
  ([:710](backend/api/routes/orders_basket.py#L710)), shadow ([:776](backend/api/routes/orders_basket.py#L776))
  and paper ([:819](backend/api/routes/orders_basket.py#L819)). Each uses
  `getattr(leg, "hold_template_exit", None)`, the same defensive pattern as the ticket route in
  [orders_place.py](backend/api/routes/orders_place.py#L2107).
- Purely additive. A leg that never sets the field behaves exactly as before.
- Tests: [test_order_source_persistence.py](backend/tests/test_order_source_persistence.py) (basket
  per-order hold block, around :513).
- Invariant: a basket leg stores its per-order hold value in the same `template_hold_override` column the
  ticket route uses.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Held Orders card already lists template-exit holds — a false lead, now pinned by a test (2026-11-02,
uncommitted this session)** — An investigation suspected that `orders_held.py`'s list query returned only
`status == 'HELD'` rows. That would miss template-exit holds, which leave the parent at `status='FILLED'`.
The suspicion was wrong. The query has been `or_(status == "HELD", hold_json.isnot(None))`
([orders_held.py:22](backend/api/routes/orders_held.py#L22)) since the original feature commit `9910f6c4`.
Two separate agents confirmed this via `git log -p --follow`.
- Regression test: `backend/tests/test_held_orders_template_exit_visibility.py`. It locks in the existing
  correct behaviour.
- Invariant: before investigating a "held order missing from the card" report, check the list query's
  `or_` clause. The template-exit case already works.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Chain template scope and remembered preference (2026-09-30, commit b8bd1b7b)** —
Two UI defects blocked option-specific template selection on Chain:
- Scope detection always resolved to the root symbol, never buy_option/sell_option,
  so wing-eligible option-specific templates could never be picked when placing
  from Chain. Fixed: `_currentScope()` in `SymbolPanel.svelte` now prefers the
  focused leg's real option-contract symbol on Chain instead of the root.
- Adding a leg could silently flip Template back to OFF using a stale remembered
  preference from an unrelated scope, even after the operator explicitly turned
  it on in the current session. Fixed: an explicit in-session choice now
  overrides the remembered-preference lookup until the next genuinely fresh
  order.
Invariant: template scope resolution must track the actual focused leg symbol,
not the root, and explicit in-session preference must survive leg additions.

> **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11).** Historical record only; do not
> reintroduce without a new design decision.

**Fill bookkeeping completeness — filled_quantity and attached GTT entries
(2026-09-30, commit b8bd1b7b)** — Three linked postback/reconcile defects
prevented template attach's full-fill gate from firing for ordinary fills:

- **filled_quantity field was never set** — Postback and reconcile writers never
  set `filled_quantity`, structurally blocking template attach's full-fill gate.
  Fixed in all 6 writer locations: `_rco_apply_fill_price` (orders.py:198),
  `_rco_stamp_fill_price` (orders.py:1124), `_rco_reconcile_apply_target`
  (orders.py:1251), `_pb_apply_status_to_row` (orders_postback.py:475),
  `_sync_apply_row_status` (orders_postback.py:134), and chase.py's
  Dhan/Groww-specific writer. Note: `filled_quantity` is always copied from
  the row's own `quantity` field (contracts), never the broker's raw filled-qty
  (which is in lots for MCX/NCO — a unit mismatch trap). Already-stuck prod
  rows with FILLED status do not self-heal and need an explicit Retry-attach
  click.
- **Wing orders never recorded in attached_gtts_json** — A second trigger
  (chase/postback race, or manual retry) could place a duplicate live wing
  order. Fixed: `_opp_build_attach_entries` (orders_place.py:579) now appends
  a `{"kind":"wing",...}` entry when `result.wing_order_id` is set.
- **"Filled" status predicate missed FILLED vocabulary** — OrderBook/LogPanel
  checked broker vocabulary (COMPLETE) but AlgoOrder rows use FILLED, blocking
  the Filled chip, template chip, and Re-attach button for algo-only fills.
  Fixed in both OrderBook.svelte and LogPanel.svelte: `st === 'COMPLETE' || st
  === 'FILLED'`.

Invariant: filled_quantity must be written whenever a row transitions to FILLED,
copied from the row's own contracts quantity; wing orders must appear in
attached_gtts_json; and status-display predicates must recognize both broker
(COMPLETE) and algo (FILLED) vocabulary.

**Post-fill position freshness (2026-09-30, commit b8bd1b7b, amends existing
entry)** — The "Position-refresh immediacy" entry (line 431) already documents
the polling loop + force_refresh pattern. Amending with two gaps closed in this
batch:
- The post-fill refresh busted only the raw broker-DataFrame cache, not the 30s
  route-level cache, so Payoff/Legs/Holdings routes could stay stale for up to
  30s. Fixed by also calling `invalidate("positions")` and `invalidate("holdings")`
  (orders.py:633-634) alongside the existing raw-cache busts.
- In production, the conn-service process has its own separate 30s cache that
  was never busted, adding another 30s of staleness and silently defeating the
  "Position-refresh immediacy" design. Fixed by threading an explicit
  `force_refresh` flag from `broker_apis.fetch_positions()` through
  `sync_wrapper` all the way to the conn service's own `/internal/positions?force=1`
  endpoint. Important nuance preserved: a routine TTL-expiry auto-force (line
  1540 in broker_apis.py) must NOT also force the conn-service hop — that would
  double every ordinary poll's broker load. Only an EXPLICIT `force_refresh=True`
  call (from `_positions_refresh_after_fill`) does.
Invariant: post-fill position refresh must invalidate both raw broker-cache and
route-level cache, and must thread an explicit force-refresh flag through the
conn-service to bust its own TTL; TTL-expiry auto-forces must not compound
with conn-service forces.

**Session-anchor bug — Day P&L baseline query (2026-09, fixed commit 93689676)** — 
Incident: closed-hours snapshot reader derives baseline batch boundary from a wall-clock-stamped 
`date` column, not from the batch's own `captured_at` timestamp. When a close-reset write 
fires just after IST midnight (e.g. MCX 23:30 + 30-min settled-offset = 00:00 next calendar day), 
it gets written with `date` = next calendar day, so a naive `date`-based cutoff lands AFTER 
that write, incorrectly including it as "yesterday's baseline" when it's actually the same 
trading session. Result: Day P&L collapses toward ~0 for overnight positions. Fix: 
`_SESSION_ANCHOR_CUTOFF_TS_SQL` in `backend/api/routes/positions.py` derives the 08:00 IST 
session boundary from `captured_at` itself (shifting back 8h, truncating, shifting forward), 
making the cutoff immune to whichever calendar day the `date` column happens to carry. 
Invariant: session boundary is always derived from the batch's own `captured_at`, never 
the wall-clock `date` column. Test: `backend/tests/test_positions_snapshot_session_anchor.py`.

**Payoff chart Exp P&L basis (C1, 2026-09)** — The displayed Exp P&L value shown ON the Payoff chart next to the expiry marker (dart position) is priced at `payoffSpot` (anchor-contract basis) instead of `liveSpot` (front-month), so the overlay value and the marker's drawn position are guaranteed to visually agree — both reference the same contract. This is a deliberate, correctly-scoped choice: the separate Legs-grid TOTAL row's Exp P&L continues to read `liveSpot` / front-month (`_legsExpPnlTotal`), a different and correct consumer. NSE underlyings (no anchor future) also live-tick via the Tier-1b fallback (reusing liveSpot's own cash-ticker lookup) so the overlay ticks live every second instead of stepping once per 5s refetch — the C2 fix for overlay-desync on NSE. A broader cross-surface SSOT consolidation landed in the same timeframe, consolidating spot/LTP, prevClose, Day P&L, and position existence onto `portfolioStore` — `payoffSpot`'s anchor-contract tier remains the one deliberate exception to the single-spot-resolver rule and was not affected by this consolidation. **Future work MUST NOT revert this to liveSpot** — the visual disagreement between marker and number (if it were to happen) is a user-facing defect. Invariant: chart value = marker position visually, always.

**Dart-vs-number second-computation bug, fixed (2026-10-23, amends the entry above)** — The original C1 fix introduced its OWN second computation: `_chartExpPnlAtSpot` in `+page.svelte` independently summed each enabled leg's Exp P&L via `_legExpPnlDisplay`/`expiryPnlWithRealised` (a simple per-leg intrinsic-at-spot formula) and passed the result as the `legsExpPnlAtSpot` prop into `OptionsPayoff.svelte`, overriding the chart's own `curveAtSpot.expiry_value` (the SAME backend curve the dart is drawn from, `yOf(curveAtSpot.expiry_value)`). That local sum could not replicate three things the backend curve (`multileg_payoff_curve`/`_leg_today_expiry_arrays`, `backend/api/algo/derivatives.py`) actually does: (a) a multi-month MCX basket — the backend scales each leg's own spot by its `scale_ratio`, the local sum priced every leg at the same shared spot; (b) a calendar/diagonal spread — the backend Black-Scholes-prices a far leg at its own remaining time-to-expiry, the local sum used plain intrinsic (T=0) for every leg; (c) a futures leg — the backend values it at the shared (scaled) grid spot, the local sum used `resolveExpiryAnchor()`, which prefers the leg's OWN independently-ticking polled LTP. All three visibly broke the "chart value = marker position" invariant whenever basis wasn't zero. Fix: `_chartExpPnlAtSpot` and the `legsExpPnlAtSpot` prop are deleted entirely (not fixed in parallel — eliminating the second computation, not reconciling two formulas, per the operator's explicit instruction). `OptionsPayoff.svelte`'s Exp P&L readout now unconditionally renders `fmtMoney(curveAtSpot.expiry_value)` — the identical value already driving the dart. Test: `frontend/e2e/derivatives_payoff_dart_number_parity.spec.js` (3 live-UI cases, one per divergence class above, each confirmed to fail against the pre-fix code + a static SSOT grep guard). Invariant unchanged: chart value = marker position, always — but now enforced structurally (one value, one reader) rather than by two formulas that happened to agree at zero basis.

**Exp P&L session-boundary fix (2026-09-27, commit 8b47be7b)** — `isExpiredHeldContract()` 
in `frontend/src/lib/data/expiryPnl.js` now compares a held F&O leg's expiry date against 
`tradingSessionDateIST()` (rolls at 08:00 IST boundary, matching this app's session convention) 
instead of `todayIST()` (bare midnight calendar rollover). All Exp P&L consumers (payoff chart, 
Legs grid, Snapshot grid, NavStrip P-pill — all funnel through this one predicate) now stay 
theoretical mark-to-spot through expiry-day close and the entire overnight window, collapsing 
to the frozen actual/settled P&L only once the next trading session actually begins (08:00 IST), 
never at bare midnight hours before market open. Invariant: Exp P&L session boundary is always 
derived from the trading-session-date convention, matching `_SESSION_ANCHOR_CUTOFF_TS_SQL` 
and the Day P&L / nav rules elsewhere in CLAUDE.md.

**Derivatives frontend parity — 08:00 boundary in pageLoad, Snapshot CE/PE misclassification, TDAY
anchor (2026-10-23; commits `79c0ca77`, `7111bbe1`, `33b66acf`)** — Three frontend derivatives
defects. Each is a view that disagreed with the rule the backend or another view already applied.
- **Expired-leg checks use the 08:00 IST boundary (3D, `79c0ca77`).**
  `buildCandidatePositions`'s `isUnresolvable` check
  ([`pageLoad.js:467`](frontend/src/lib/derivatives/pageLoad.js#L467)) and `buildCleanLegs`'s
  safety-net filter ([`pageLoad.js:668`](frontend/src/lib/derivatives/pageLoad.js#L668)) compared expiry
  against bare-midnight `todayIST()`. `expiryPnl.js` already used `tradingSessionDateIST()`. Between
  00:00 and 08:00 IST after an expiry day, the chart dropped a leg still inside its freeze window. That
  reproduced the GOLDM flat-zero curve eight hours early. Both sites now use `tradingSessionDateIST()`.
  The draft-position check further down the same file still uses `todayIST()`. It was outside this
  cluster's scope. `/strategy-analytics` floors T at 0 for an at-or-past-expiry leg, so an included
  leg prices at intrinsic value, not an error. See "Exp P&L session-boundary fix" above.
- **Snapshot no longer reads equity tickers ending in CE or PE as options (3E, `7111bbe1`).**
  `rollupByUnderlying` and `perRootReduce` in
  [`derivativesMath.js`](frontend/src/lib/data/derivativesMath.js#L504) used a bare `/(CE|PE)$/`
  regex. RELIANCE or BAJFINANCE then produced a spurious underlying row, while TOTAL correctly
  excluded it. Both functions now use `isFOSymbol()`
  ([`derivativesMath.js:662`](frontend/src/lib/data/derivativesMath.js#L662)). This is the same class
  as "Auto-pairing is CE/PE-aware" above. Four test fixtures with a malformed `...CFUT` shape were
  corrected to real Kite futures shapes, because the stricter gate rejects them.
- **TDAY-at-spot anchors to the backend's curve anchor (3F, `33b66acf`).** `_pollSpot` returned the
  first enabled candidate's `underlying_ltp`, whatever its contract month. The merged payoff curve is
  anchored to `strategy.spot_anchor_contract`. On a calendar or diagonal MCX basket where a far-month
  leg came first, TDAY interpolated at the wrong price. Then TDAY-at-spot disagreed with the candidates'
  actual P&L. `resolveAnchorPollSpot()` ([`pageLoad.js:251`](frontend/src/lib/derivatives/pageLoad.js#L251))
  matches on contract month via `decomposeSymbol`, because the anchor is always a futures symbol. It
  falls back to the first enabled candidate when there is no anchor (non-MCX) or no leg's month matches
  (the common single-month case). This is the TDAY theoretical curve alignment. It is related to, but
  distinct from, the Exp P&L readout in "Payoff chart Exp P&L basis" above.
- Invariant: the derivatives views agree on one session boundary, one F&O classifier, and one anchor
  contract.

**Pre-open LTP pinning — last_price = prev_close until each row's own segment opens (2026-10-22,
commit `0538f0a7`, MCX open time corrected back to 09:00 later the same day)** — The system's
broker-connectivity window (08:00–23:31 IST) is wider than each exchange segment's own trading
session. Once the broker reconnects at 08:00, live LTP flows immediately, and MCX options can
carry a reference price tied to international gold before the local order book opens. Left alone,
that produced a phantom Day P&L move before any real trade (live incident: `GOLD26OCT142000PE`
last_price 439 vs prev_close 420; about −₹7,050 across two accounts' GOLD books). Real segment
open times, from `market_segments` in
[backend_config.yaml](backend/config/backend_config.yaml): NSE/equity 09:15, MCX/commodity 09:00.
A same-day intermediate change moved MCX to 09:30 on an unverified verbal claim; MCX's own official
circular (MCX/TRD/068/2026) confirms non-agri commodities trade from 09:00 IST, and the 09:30 value
was reverted the same day once that circular was checked. There is no source supporting a 09:30 MCX
open.
- **Predicate:** `is_segment_pending_open(exchange, now)` in
  [snapshot_gate.py](backend/api/helpers/snapshot_gate.py). True when the exchange's segment has not
  genuinely opened per `_segment_is_open()` (holiday and special-session aware). It matches
  `quote.py`'s exchange-membership rule, not `agent_engine.py`'s `_EXCHANGE_TO_SEGMENT` table.
  Fail-open: an unrecognised exchange or a config/holiday error returns False, so the live value is
  kept. A row is never pinned forever by accident.
- **Prewarm:** `prewarm_pending_open_segments()` awaits the special-sessions cache before the sync
  predicate runs on the main loop. This is the same cold-cache fail-open class as the 2026-10-20
  residual sweep.
- **Pin, positions:** `_resolve_pending_open_exchanges` then `_pin_pending_open_rows` in
  [positions.py](backend/api/routes/positions.py); the `price_source` tag comes from
  `_apply_pending_open_tag`. The pin runs AFTER `apply_day_change_backstop`, so it has final
  authority over day_change.
- **Pin, holdings:** `_pin_pending_open_holdings` and `_apply_pending_open_tag_holdings` in
  [holdings.py](backend/api/routes/holdings.py).
- **Upstream prev_close:** `_override_stale_close_from_snapshot` (positions.py) and
  `_override_stale_close_for_holdings` (holdings.py) run first and set prev_close from
  `daily_book.ltp`. The pin reads that value.
- **Call sites:** the perf poller in [background.py](backend/api/background.py) (holdings and
  positions pin blocks) and the live-session NAV fallback in
  [auth.py](backend/api/routes/auth.py).
- **Pinned values:** `last_price = prev_close`; `unrealised = (prev_close − avg_price) × qty`;
  `pnl = realised + unrealised`; `day_change`, `day_change_val`, `day_change_percentage = 0`;
  `price_source = 'pending_open'`. Both Day and Lifetime P&L pin, since no local trade has happened
  yet. The closed-hours snapshot path is untouched. No frontend change is needed:
  `nav.js:baseDayPnlForPosition` reads ~0 once `pnl` equals `prev_settlement_pnl`.
- **Invariant:** last_price never diverges from prev_close until the row's own exchange segment has
  genuinely opened. The 08:00 system window is NOT the trigger.
- **Shared-config note (2026-10-22):** `market_segments.commodity` open moved 09:00 → 09:30 → back
  to 09:00 (final, correct value), all the same day. The value is shared config, so the change is
  not specific to pinning. Confirmed readers of `market_segments` include `/market/status`, the
  quote gate, and watchlist movers, plus the order-path gates that route through
  `_segment_is_open()`. When the `exchange_clock` cache is warm, `_get_segments()`
  ([background.py](backend/api/background.py)) sources gate hours from the DB `exchange_schedule`
  table instead of YAML, so gate-shaped consumers (watchdog, perf probe, simulator guards) may still
  read the DB hours. Frontend duplicate: `MCX_OPEN_MIN` in
  [marketHours.js](frontend/src/lib/marketHours.js) must change in lockstep with the YAML.

**Market-cycle event tokens — agents can trigger on a segment's open/close state (2026-10-22)** —
This resolves the "Dormant" claim in the "Segment flags honour overrides" bullet
([CLAUDE.md](CLAUDE.md#L653)), which said no live reader of `_ae_segment_flags()`'s keys existed.
Before this round that was stronger than dormant: the dict was a local variable in `run_cycle()`
and never reached any grammar resolver. The older `minutes_since_open` token still reads
`alert_state['session_start']`, so that part of the earlier note remains true.
- **Plumbing:** `_build_context()` emits the per-segment flags. `run_cycle()` stores them as
  `context["segment_flags"]` ([agent_engine.py](backend/api/algo/agent_engine.py#L3464)).
  `_cycle_evaluate_agent()` passes them to `Context.segment_flags`
  ([agent_engine.py](backend/api/algo/agent_engine.py#L3002),
  [agent_evaluator.py](backend/api/algo/agent_evaluator.py#L248)). The dry-run path passes its base
  context through `_build_dry_run_response()`
  ([routes/agents.py](backend/api/routes/agents.py#L537)). This dict is separate from the sim
  `market_state` override, so a stale override cannot freeze these flags.
- **Tokens:** ten condition/metric tokens are defined in
  [agent_grammar.yaml](backend/config/grammars/agent_grammar.yaml#L369) and resolved in
  [grammar.py](backend/api/algo/grammar.py#L573).

| Token | Value |
|---|---|
| `is_mcx_open`, `is_nse_open` | 1.0 while the segment's session is open, else 0.0 |
| `minutes_since_{mcx,nse}_open` | Minutes since today's open; `None` while closed |
| `minutes_until_{mcx,nse}_close` | Minutes to today's close; `None` while closed |
| `minutes_until_{mcx,nse}_open` | `0` once open; `None` after today's close |
| `is_past_holiday_refresh` | 1.0 after `holiday_refresh_time` (default 05:30 IST), else 0.0 |
| `is_past_window_open` | 1.0 after today's 08:00 IST boundary, else 0.0 |

- **`is_past_window_open` is not `is_segment_pending_open()`.** That predicate has no 08:00 check
  and is true at 02:00 and 08:30 alike. This token uses `session_date_of(now) == now.date()` from
  [expiry_freeze.py](backend/api/algo/expiry_freeze.py), so 00:00–07:59 counts as the prior session.
  Known mismatch: the YAML description says "0.0 during the closed overnight window", but
  23:31–23:59 reads 1.0. Correct the description; the code is right.
- **`None`, never a coerced 0, when not applicable.** `_ae_segment_flags()` writes
  `minutes_since_*_open = 0` while closed for its other callers. The resolvers gate on the open
  flag, so a closed segment never reads as "just opened".
- **Evening-holiday anchor.** The `and is_open` guard was removed from the 17:00 anchor in
  `_ae_segment_flags()` ([agent_engine.py](backend/api/algo/agent_engine.py#L2464)). Before 17:00 on
  an MCX evening-holiday, `minutes_until_mcx_open` now counts to 17:00, not the regular open.
- **Clock-only refresh check.** `is_past_holiday_refresh` tests the clock only. It does not confirm
  that the refresh job ran or succeeded.
- **Existing agents.** `market-open-nse` and `market-status-report` still use `fire_at_time` and do
  not need migrating. `market-preclose-mcx` was retired 2026-10-28 and replaced by
  `market-preclose-mcx-v2`, which uses `minutes_until_mcx_close <= 30` and has no `fire_at_time`.
  `market-preclose-nonmcx` uses the same condition on `minutes_until_nse_close`. The retired slug
  was not reused, so the stale row is pruned and the new one is seeded fresh.
- **Tests:** [test_market_cycle_tokens.py](backend/tests/test_market_cycle_tokens.py), 32 tests.
- **Invariant:** a state-change trigger must treat a missing flag as unknown, never as closed or
  zero. An empty `segment_flags` (event-feed or hand-built `Context`) yields `None` for every token.

**Expiry pre-close alert + auto-close — one agent each covering MCX + NFO, same identification
for both, order-level hold-by-default (2026-10-29)** — `expiry-day-mcx-v2`/`expiry-day-nse-v2`
(the per-exchange retime from earlier the same day) were retired a few hours later and
consolidated, per three direct operator instructions: "create one agent for order placing and
one agent for alert instead of two", "why can't you have one agent for nfo and mcx" / "let the
function that you register identify the positions, 30 mins before market close, etc.", "alert
agent 30 mins before expiry market closure, close agents 25 mins before". Final shape:
- **`expiry-day-preclose-alert`** (high tier) and **`expiry-day-itm-auto-close`** (critical
  tier), both `schedule="always"`, no `fire_at_time`, `cooldown_minutes=1320` → 180 → **30 (as of
  2026-11-22, see the amendment below)**, each a single flat leaf condition
  (`is_expiry_preclose_alert_window==1` / `is_expiry_preclose_close_window==1`). The exchange-loop
  and lead-time check live inside the metric resolver
  ([grammar_tokens/metric_is_expiry_preclose_alert_window.py](backend/api/algo/grammar_tokens/metric_is_expiry_preclose_alert_window.py)
  + its `_close_window` sibling, threshold 25 → **60 (as of 2026-11-22)**, not 30 → **65**), not a
  DSL compound tree — each reads the already-computed cheap tokens (`is_{mcx,nse}_expiry_today`,
  `minutes_until_{mcx,nse}_close`, no broker call) for BOTH exchanges and returns one boolean.
- **180-min cooldown, not 22h — deliberate, not an oversight (superseded 2026-11-22 — see the
  amendment below; the "not 22h" reasoning below still holds, only the exact minute value
  changed).** Both agents share ONE metric name across MCX and NFO, and the per-fire latch key is
  `(agent_slug, metric, scope, account)` with no exchange dimension (`funds.total`-scoped, no
  account/underlying to key on). A 22h cooldown would let NFO's ~15:00 fire suppress MCX's own
  ~23:00 fire the SAME day — NFO structurally always precedes MCX (15:30 vs 23:30 close), so this
  is a real bug class, not hypothetical. 180 min covers one ~30-min firing window (no
  same-exchange double-fire) while clearing hours before the ~7.5h gap to the other exchange's
  window. Pinned by
  `test_expiry_day_and_preclose_agents.py::TestExpiryDayAgentsSameDayNoSuppression`.
- **Identification is shared, not duplicated.** Both the alert's render helper
  (`_v2_expiry_position_breakdown()`, agent_engine.py, called from `_v2_send_rich_alert`'s
  reminder-only branch) and the order-placing action (`_action_live_expiry_auto_close`,
  actions_live.py) call `ExpiryEngine.scan_positions()` — confirmed read-only (fetches
  positions/instruments/LTP only, no order placement) and the backend's own mirror of the
  Derivatives Exp-close tab (confirmed: `derivativesMath.js:350` —
  `"// Equity: ITM → close, OTM → otm. No netting on NFO."` — matches `ExpiryEngine` exactly). MCX
  gets the real 4-rule theta-priority netting on ITM/NTM legs only (`residual_qty != 0` → needs
  closing); NFO gets unconditional ITM/NTM closing with no netting exception. The action was
  generalized to run ONE scan covering both exchanges (previously two separate agents, one scan
  each, restricted to one exchange via a `params.exchange` the action no longer requires —
  `agent_grammar.yaml`'s `expiry_auto_close` token's `exchange` param moved `required: true` →
  `false`, golden baseline updated to match). `before_cutoff()` per-exchange gating was removed
  from the action — the agent's own condition already gates timing, so a second,
  independently-configured gate inside the action would just be a second place the same decision
  could disagree.
- *Correction, 2026-11-12 — two points above are incomplete.* (1) `scan_positions()` is still the
  classifier for the two original agents only. The `expiry-mcx-risk-alert`/`expiry-nfo-risk-alert`
  condition resolvers do not call it. They use `classify_from_context()` or a `qty != 0` filter,
  for a reason the 2026-11-12 entry below sets out. (2) The action is not ungated by exchange. It
  keeps only the exchanges currently inside their own pre-close window, via
  `_expiry_preclose_exchanges()` ([actions_live.py:1831](backend/api/algo/actions_live.py#L1831)),
  then filters the scan result to them ([:1847](backend/api/algo/actions_live.py#L1847)). The
  condition decides whether the action runs. This filter decides which exchange's positions it
  closes. `before_cutoff()` is still not used.
- **Wording never claims a verdict it can't back.** *Amended 2026-11-27 — the demoted-line
  formats described here are REMOVED.* `netted: ROOT` (MCX) and `no action (OTM): ROOT` (NFO) no
  longer render. The section now lists only the positions that need closing, per-account and
  per-symbol, with no "netted"/"no action" rows at all
  ([agent_engine.py:1532-1540](backend/api/algo/agent_engine.py#L1532)). Its `section is None`
  meaning changed with it: it is also true when expiring positions exist but none need closing,
  and both fallbacks share one wording. The rule that still holds: never say "safe" or "hedged,
  no action needed" for MCX, because a long-CE+long-PE pair can still devolve into a naked future
  if spot lands between strikes. Original (superseded) wording follows. MCX: a root with zero
  `needs_close` legs renders demoted/last as `netted: ROOT`, NEUTRAL wording only. NFO: an OTM
  leg renders demoted/last as `no action (OTM): ROOT`, never "netted" (no pairing step exists for
  equity at all). A `scan_positions()` failure renders an
  explicit `(position detail unavailable...)` note, never a silent blank (which would read as a
  false "all clear" — the same "Staleness indicator freeze rule" invariant applied here).
- **Order-level safety was already built — no new plumbing.** `expiry-day-itm-auto-close` ships
  `status="active"` deliberately: it is a brand-new slug, so it is NOT bound by
  `_ae_guard_seed_status`'s "Ships INACTIVE" fail-safe (that guard triggers only on the literal
  phrase appearing in a seeded agent's own description, by design — see the "Kind classification"
  entry elsewhere in this file for the sibling schedule-only-sentinel guard). The real safety net
  is `ExpiryEngine.close_positions()`'s pre-existing `expiry_close_held()` check
  (`order_hold_gate.py`, `HoldCategory.EXPIRY_CLOSE`, `DEFAULT_HELD=True`) — every close lands as a
  `HELD` `AlgoOrder` row via `record_held_order()`, no broker call, unless the operator has
  explicitly turned on `hold.expiry_close_released` (exposed as `expiry_close_hold_enabled` on
  `/admin/settings`, inverted naming documented inline in `admin.py`: `true` = held, the default).
  Once released, a close already routes through the real chase engine
  (`chase_order(..., intent="close")`) — this was true of `close_positions()` before this change
  and needed no new wiring.
- **Paper/sim dry-run generalized too.** `_paper_expiry_close`/`_sim_expiry_close`
  (actions_paper.py/actions_sim.py) now default to both exchanges when `params.exchange` is
  absent (matching the live action), while an explicit `exchange` param still restricts to one
  (old shape, or a test).
- Tests: `test_expiry_day_and_preclose_agents.py` (agent shape, flat conditions, cooldown,
  same-day no-suppression regression), `test_expiry_position_breakdown.py` (wording rules, masked
  accounts, lot-size fallback, multi-account never pooled, degraded-scan note).
- **Known coupling with the pre-existing background 09:20 IST task** (`background.py`,
  prod-only, `ExpiryEngine.run()`, `_start_offset_h` = `algo.expiry_start_offset_hours` setting,
  code default 2h but overridden to 0.5h on prod — see the 2026-11-22 amendment below for the
  current live value and the agent retime it needs to track) — intentionally left running
  side-by-side, unchanged. It also routes through `close_positions()`'s same hold check, so the
  two mechanisms cannot double-place a live order even though they can both independently attempt
  the same close on the same day; whichever runs first stages (or places, once released) the HELD
  row, and the second finds nothing new to close.
- *Amended 2026-11-22 (operator: "I want the unnetted in the money positions to be closed by the
  agents one hour before market close").* Lead times retimed:
  `expiry-day-preclose-alert` 30→**65** minutes, `expiry-day-itm-auto-close` 25→**60** minutes
  (applies to BOTH MCX and NFO — one shared resolver, not per-exchange). The lead time is now a
  genuine factory PARAMETER (operator: "the time should be a parameter in the function in the DSL
  grammar to make it generic") — `_metric_factory_is_expiry_preclose_window(lead_minutes)`
  ([metric_is_expiry_preclose_alert_window.py](backend/api/algo/grammar_tokens/metric_is_expiry_preclose_alert_window.py)),
  mirroring the pre-existing `metric_max_drawdown_pnl.py` factory precedent — `ALERT_LEAD_MINUTES`
  (65) and `CLOSE_LEAD_MINUTES` (60, in the `_close_window` sibling file) are both produced by
  calling this one factory, never a second copy of the exchange-loop logic.
  - **Cooldown dropped 180→30 min on both agents, closing a real coverage gap the wider window
    opened.** At the old 25/30-min windows, a single scan close to close was an acceptable
    approximation. At 60/65 min, MCX had no periodic re-scan of its own between that one scan and
    close — unlike NFO, which already re-scans every `algo.expiry_rescan_minutes` (default 30)
    inside the legacy `ExpiryEngine.run()` loop. A leg that turned genuinely unnetted-ITM in that
    last hour would have gone unflagged until next-day review. 30 min — the SAME default cadence
    NFO's own loop already uses — lets `expiry-day-itm-auto-close` re-fire ~2× inside its own
    window (T-60, T-30), re-running `scan_positions()` each time. A re-fire only ever stages a
    genuinely NEW leg — see the dedicated double-close fix immediately below, which closes a gap
    this paragraph's first version got wrong (it claimed the pre-existing per-leg dedup guard alone
    made this safe; it does not). `expiry-day-preclose-alert` gets the identical cooldown so the
    operator is re-notified of a newly-staged leg too, not left to notice only from the Held Orders
    card. The shorter cooldown also removes the cross-exchange-suppression risk a long cooldown
    would otherwise create at a short gap (it was already proven safe at 180 min for the much
    larger NFO-to-MCX gap; 30 min is safe a fortiori).
  - **Double-close fix (2026-11-22, found before this ever reached a real expiry day).** A
    released-and-still-chasing leg could get a SECOND HELD row from the next re-scan, because
    `record_held_order()`'s dedup guard matches `status == 'HELD'` only —
    `release_held_order()` sets a released row to `status='OPEN'` while it chases, so a re-scan
    mid-chase saw the position still open, `needs_close` still True, and no HELD row to match
    against. Releasing that second row too would place a second real close and flip the position.
    Fixed in `close_positions()` ([expiry.py](backend/api/algo/expiry.py)) via
    `_exp_leg_in_flight_this_session(account, symbol, exchange, side)`, which skips a leg — for
    BOTH the held-staging branch and the live-chase branch — when any `AlgoOrder` for that exact
    identity from the CURRENT trading session (`expiry_freeze.session_date_of`) is still `HELD`,
    `OPEN`, or `CANCEL_FAILED`. Fails toward SKIPPING on a lookup error (the opposite direction
    from the sibling `_al_agent_close_recently_cancelled_this_session` check in
    `actions_live.py`, which fails open because it only gates a re-ALERT, not a second real
    order). This also closes the identical, pre-existing gap in the legacy NFO re-scan loop inside
    `ExpiryEngine.run()`, which shares `close_positions()`. **Known, accepted residual**: if the
    operator CANCELS (not releases) a T-60 HELD row outright, `HoldCategory.EXPIRY_CLOSE` has no
    cancel-suppression (unlike `AGENT_CLOSE`'s own session-scoped cancel-suppression check), so
    the row reappears at the next re-scan — still only ever staged as a new HELD row, never a
    live order, so this residual is a UX annoyance (seeing the same leg come back), not a
    double-close risk. Not fixed here; an explicit operator decision if it needs to be.
  - **Morning preview — two new agents (2026-11-22; operator: "the morning mcx or nfo message,
    instead of just showing it is market close day, it should show the positions that need to be
    closed at that time").** `expiry-day-mcx-morning-preview` and `expiry-day-nse-morning-preview`
    (both tier `high`, `cooldown_minutes=1320`, `actions=[]`, tg+email+ntfy(high)+log) fire once in
    the morning on an expiry day, once that exchange's own session has been open at least 5
    minutes (so a real LTP tick has landed) — via `_v2_expiry_morning_preview(context, exchange)`
    ([agent_engine.py](backend/api/algo/agent_engine.py)), the SAME `ExpiryEngine.scan_positions()`
    + `_v2_expiry_exchange_section()` identification the pre-close sibling uses, explicitly framed
    as "Tentative — priced at today's opening LTP, not a final determination" (final staging still
    happens later, 1 hour before close, via `expiry-day-itm-auto-close`).
    - **Deliberately TWO separate agents, not one shared agent like the pre-close pair.** MCX opens
      09:00, NSE 09:15 — only ~15 min apart, far too close for a shared-metric design to be safe.
      Worse: `_cycle_in_cooldown` ([agent_engine.py](backend/api/algo/agent_engine.py)) gates at the
      AGENT level, not per-leaf/per-metric — once ANY leaf of a single agent's condition fires
      (whether a shared flat boolean or a compound `any[]` of two per-exchange leaves makes no
      difference), `_ae_cycle_eval_and_buffer` skips evaluating that agent at all until its own
      cooldown clears. On a day both exchanges expire, one shared agent firing for MCX at ~09:05
      would silence that same agent's own evaluation of NSE's branch at ~09:20 too. Two independent
      agents, each with its own `cooldown_minutes` and `last_fired`, is the only shape that is safe
      — the exact same reasoning `market-preclose-mcx-v2`/`market-preclose-nonmcx` already use as
      two separate agents instead of one merged one.
    - **Token: `_metric_factory_is_expiry_morning_preview_window(exchange, open_buffer_minutes)`**
      ([metric_is_expiry_morning_preview_window.py](backend/api/algo/grammar_tokens/metric_is_expiry_morning_preview_window.py)),
      bound twice (`is_mcx_expiry_morning_preview_window`, `is_nse_expiry_morning_preview_window`,
      both `OPEN_BUFFER_MINUTES=5`) — same factory-parameterization pattern as the pre-close pair's
      own `_metric_factory_is_expiry_preclose_window(lead_minutes)` (operator: "the time should be
      a parameter in the function... to make it generic").
    - **Renderer takes an explicit single `exchange`, never a re-derived set.** Unlike
      `_v2_expiry_position_breakdown()` (the pre-close sibling, which re-derives "which exchange(s)
      currently qualify" because its one shared agent's match carries no exchange identity),
      `_v2_expiry_morning_preview()` is always called with the CALLER's own exchange, so it can
      never render the wrong exchange's section even if both happen to qualify at the same instant.
    - `_v2_send_rich_alert`'s slug-gated breakdown injection was extracted into
      `_v2_reminder_line_with_expiry_breakdown()` to keep `_v2_send_rich_alert` under the CC gate
      once the second slug branch was added.
    - Status quo, left alone: `expiry-day-positions-alert` (a pre-existing, inactive, differently-
      scoped `days_until_expiry<=1.5` reminder agent) was considered as a candidate to repurpose for
      this feature, but left untouched — a different scope/schedule shape, and retiring it would
      have required updating four unrelated test files that use its slug only as a convenience
      stand-in example, for no behavioral benefit.
  - `expiry-day-itm-auto-close` gained `ntfy(high)` alongside its existing telegram+email+log — a
    real-money staging alert needs an urgent mobile push, matching the sibling alert agent's own
    channel set. Added via the pre-existing additive-sync in `_ae_sync_existing_builtin()`, so an
    already-seeded prod/dev row picks it up on next restart with no migration needed.
  - `expiry-nfo-risk-alert`'s own pre-close suppression leaves (both the NFO and MCX branches)
    retimed 30→65 too, so the risk alert stays quiet for the whole widened window the preclose
    alert now covers, not just the last 30 of 65 minutes. The one-time
    `_AE_CONTENT_MATCHED_COND_MIGRATIONS["expiry-nfo-risk-alert"]` trigger shape was replaced with
    the exact byte-for-byte 30-min merged `any[]` shape — confirmed live via a direct `psql` read
    on BOTH `ramboq` (prod) and `ramboq_dev` before the edit — so the already-seeded row
    force-upgrades to the 65-min shape on next restart.
  - **Follow-up still pending at commit time, tracked outside code**: `algo.expiry_start_offset_
    hours` needs to move from its current live value (0.5h) to 1.0h on both dev and prod settings
    tables — a runtime config value, not code — so the legacy background task's own close pass
    targets the same T-60 moment instead of a stale T-30 second pass (which would otherwise risk a
    second HELD row for a leg already released and mid-chase from the first pass — dedup only
    matches `status='HELD'` rows, not an in-flight chase).
  - Tests: `test_expiry_day_and_preclose_agents.py` (lead times, cooldown, ntfy, a new case proving
    a >30-min-later re-fire inside the same window is now ALLOWED — the periodic re-scan this
    retime exists for), `test_expiry_same_window_consolidation.py` (suppression-window literals),
    `test_expiry_logic.py` (two new end-to-end tests driving the REAL action + REAL
    `ExpiryEngine.scan_positions()`/`close_positions()` — only broker fetch calls mocked — proving
    a genuinely unnetted-ITM MCX leg is staged via `record_held_order()` and never reaches
    `chase_order()` while `hold.expiry_close_released=False`, and the reverse once released).
- Invariant (*scope amended 2026-11-12* — holds for the two original agents, not the two risk-alert
  condition resolvers; see the correction bullet above and the 2026-11-12 entry): alert and auto-close
  identification can never disagree — they call the identical `ExpiryEngine.scan_positions()`. A root's "unnetted"/"ITM" classification is never duplicated
  into a second, independent implementation.

**`expiry-day-itm-auto-close` silently ran in paper mode on its first live trading day —
`trade_mode` was never read by the builtin-agent builder (2026-10-31, live incident, GOLD's
October MCX expiry)** — The seed spec above never set `trade_mode`, so this brand-new agent
silently inherited `execution.default_agent_trade_mode` ("paper", the system-wide default for
every new agent). Separately, `_ae_build_agent_row()` ([agent_engine.py](backend/api/algo/agent_engine.py))
never read a `trade_mode` key from the spec at all, so even an explicit value would have been
ignored on first insert. Confirmed live: `ExpiryEngine.scan_positions()` genuinely found 7 real
unnetted legs across two real accounts at the 23:06 IST fire, and `execute()`'s `_resolve_mode()`
routed the close through `PaperTradeEngine` — 7 `algo_orders` rows landed as
`mode='paper', engine='paper', status='UNFILLED'`, with zero effect on the real book. The
designed safety net (a real `HELD` row via `HoldCategory.EXPIRY_CLOSE`) never engaged, because
paper mode never reaches that code path at all. No loss occurred this time — the operator was
independently, heavily trading these exact positions manually that evening (`algo_orders.agent_id
= 34`, the literal `"manual"` sentinel row, not an automated agent — an earlier draft of this
investigation misread that id as a live chase/scale agent, which it is not) — but the mechanism
that was supposed to be the backstop silently no-op'd the whole time.
- Fix: `_ae_build_agent_row()` now reads `trade_mode` from the spec when present, and only then
  — every other builtin (none of which specify it) keeps the exact same SQLAlchemy column-default
  behaviour as before (`default="paper"`, applied at INSERT, not at bare object construction).
  `expiry-day-itm-auto-close`'s own spec now carries `"trade_mode": "live"` explicitly.
- `seed_agents()`'s restart-sync (`_ae_sync_existing_builtin`) treats `trade_mode` as
  operator-tunable and does NOT force-sync it on an existing row (same convention as `status` for
  ordinary builtins) — so fixing the spec alone does not retroactively correct an already-seeded
  row. The existing DB row (id 98 on both dev and prod) was corrected with a one-time manual
  `UPDATE agents SET trade_mode='live' WHERE id=98`.
- Tests: `test_builtin_status_sync_preserves_operator_choice.py::TestBuildAgentRowReadsTradeModeFromSpec`,
  `test_expiry_day_and_preclose_agents.py::TestExpiryDayItmAutoCloseAgents::test_trade_mode_is_live`
  (class renamed, now parametrized across both exchange-pure agents — see the 2026-11-26
  amendment below).
- Invariant: a builtin agent spec that explicitly needs `trade_mode: "live"` to reach its own
  real safety-gate path (hold-by-default, or any other live-only gate) must say so explicitly in
  its own spec dict — never rely on the system-wide default, which is paper for every new agent.

**Amended 2026-11-26 — split exchange-pure, same failure class as the risk-alert pair above.**
Live incident: "Expiry pre-close" (agent #97, slug `expiry-day-preclose-alert`) fired at 22:50 IST
with a self-contradicting body — title "a held MCX or NFO position expires today, within 65
minutes of that exchange's close", body "No MCX F&O positions are expiring today — nothing to
close." Operator: "this is alert is confusing... check all alerts for the issue." Two compounding
defects, both fixed:
- **Cross-exchange conflation** — the shared, no-exchange-identity condition is the exact failure
  class `expiry-nfo-risk-alert`/`expiry-mcx-risk-alert` were split for earlier that same day (see
  the entry below). A full audit of every `BUILTIN_AGENTS` entry confirmed this pair was the ONLY
  remaining combined-exchange agent in the system.
- **Day-early false trigger** (the proximate cause of this specific message) — the window gate read
  `is_mcx_expiry_today`/`is_nse_expiry_today`, a ≤1.5-day lookahead (deliberately loose for OTHER
  callers, e.g. a possible future T-1 warning), so it could go true for MCX purely because a
  position expires TOMORROW, while `ExpiryEngine.scan_positions()`'s own exact `expiry == today`
  filter then correctly found nothing. New `_is_exchange_expiring_exactly_today()`
  ([metric_is_expiry_preclose_alert_window.py](backend/api/algo/grammar_tokens/metric_is_expiry_preclose_alert_window.py))
  requires `days_to_expiry < 1.0`, reusing `_scope_positions_expiring_today`'s own parsing/close-time
  primitives without touching that function's ≤1.5-day semantic for its other callers.
  `metric_is_expiry_morning_preview_window.py`'s own per-exchange factory switched to the same
  exact-today check — it was already exchange-pure (no conflation risk) but shared the same
  day-early self-contradiction risk.
- **Retire + reship**, matching this section's own stated convention for a condition-SHAPE change:
  `expiry-day-preclose-alert`/`expiry-day-itm-auto-close` (agent ids 97/98 on prod, 178/179 on dev,
  confirmed via direct query to carry zero currently-HELD orders before the cutover) are retired,
  replaced by four exchange-pure agents — `expiry-day-mcx-preclose-alert`,
  `expiry-day-nse-preclose-alert`, `expiry-day-mcx-itm-auto-close`, `expiry-day-nse-itm-auto-close`
  — each with its own metric
  (`_metric_factory_is_expiry_preclose_window_for_exchange(exchange, lead_minutes)`, bound twice per
  lead time, mirroring the morning-preview factory's own precedent) and its own `topic`
  (`expiry_warning_{mcx,nse}_{preclose,close}` — distinct from `expiry_warning_mcx`/
  `expiry_warning_nfo` and the shared `expiry_warning`, so a same-tick co-fire between any two of
  these agents can never merge match data into one winner's body).
- **The action needed zero code changes.** `_action_live_expiry_auto_close`
  ([actions_live.py](backend/api/algo/actions_live.py)) already supported narrowing to one exchange
  via `params.exchange` (the 2026-11-24 audit-finding-#4 fix) — each new itm-auto-close agent simply
  sets it (`{"exchange": "MCX"}` / `{"exchange": "NFO"}`), reusing the action's own pre-existing
  intersection-with-the-real-window logic unchanged.
- **The render function is now single-exchange**, mirroring `_v2_expiry_morning_preview`'s own
  already-proven shape: `_v2_expiry_exchange_breakdown_or_empty(exchange)` is the shared core (scan,
  render, or an explicit "no positions" fallback — never blank), and `_v2_expiry_preclose_alert_section
  (context, exchange)` is its thin pre-close wrapper. The old `_v2_expiry_position_breakdown()`
  (which re-derived an exchange SET internally) is deleted.
- **Devil's-advocate finding, resolved before shipping, not merely assumed:** retiring the old agent
  rows could in principle orphan a HELD order's `agent_id`. Traced end to end —
  `resolve_origin()`/`_fetch_agent_name_map()` degrade to a generic `"Agent #{id}"` label, never
  raise, confirming this is cosmetic-only for display. The ONE place a missing agent row has a real
  functional effect is `_agent_close_auto_release_sweep_once()`'s kill-switch
  ([background.py](backend/api/background.py)): `agent is None` skips auto-release for that row
  (it stays HELD, needing a manual release) rather than raising. Confirmed via direct query on both
  prod and dev before this shipped: zero currently-HELD rows reference either retired agent id, so
  this residual risk was real in principle but did not apply to tonight's cutover.
- **Deploy timing, non-negotiable per the same devil's-advocate review:** this must not reach
  dev/main while MCX's own pre-close window is still open the night it ships — restarting mid-window
  would cold-start the new agents' cooldown/latch state. Held on `workshop` until after that night's
  MCX close.
- Tests: `test_expiry_day_and_preclose_agents.py` (rewritten: `TestExpiryDayPrecloseAlertAgents`,
  `TestExpiryDayItmAutoCloseAgents`, `TestExpiryDayAgentsExchangePurity`,
  `TestIsExchangeExpiringExactlyToday`, `TestExpiryPrecloseExchangePurityAtTokenLevel`, plus updated
  `TestRetiredSlugs`/`TestReminderOnlyLine`/`TestExpiryMorningPreviewFactory`);
  `test_expiry_position_breakdown.py` (migrated from the deleted combined function to
  `_v2_expiry_preclose_alert_section`); `test_expiry_logic.py` and
  `test_expiry_close_release_e2e.py` updated for the new slugs/exact-today semantics.
- Invariant: a per-exchange pre-close/auto-close agent's own window check must agree with
  `ExpiryEngine.scan_positions()`'s exact `expiry == today` filter — never a looser lookahead buffer
  borrowed from a different caller's own, deliberately wider, semantic.

**Expiry risk alerts re-based onto the expiry classifier; three expiry-day alerts de-duplicated in
the 30-minute pre-close window (2026-11-12, uncommitted)** — Two linked changes to the expiry-day
alert set, plus a precise record of which classifier each caller uses. This extends the 2026-10-29
consolidation above. It does not replace it.
- **One classification function, two entry points, MCX only.** `ExpiryEngine.classify_prepared()`
  ([expiry.py:620](backend/api/algo/expiry.py#L620)) is the pure step. It sets moneyness, theta, the
  4-rule MCX netting and the NFO ITM/NTM flag on a list of positions, with no broker call. It does
  read the in-process `algo.*` settings through the constructor. `scan_positions()`
  ([:650](backend/api/algo/expiry.py#L650)) fetches from the broker, then calls it
  ([:695](backend/api/algo/expiry.py#L695)). `classify_from_context()` ([:1020](backend/api/algo/expiry.py#L1020))
  builds the same `OptionPosition`/`FuturePosition` shapes from `ctx.position_rows` and
  `ctx.spot_prices` ([_opt_from_row :958](backend/api/algo/expiry.py#L958), [_fut_from_row :996](backend/api/algo/expiry.py#L996)),
  then calls `classify_prepared()`. The MCX netting math has one copy. The NFO path does not use it.
- **Why the second entry point exists.** `scan_positions()` makes blocking broker calls (positions,
  instruments, LTP). A condition resolver runs synchronously on the main loop inside
  `_cycle_evaluate_agent`. Calling `scan_positions()` there would stall chase polls, postbacks and SSE
  on every cycle. `classify_from_context()` takes the same inputs from data the engine already fills
  once per cycle, so it adds no broker call.
- **Which function each caller uses.**

| Caller | Path | Classifier |
|---|---|---|
| `expiry-day-preclose-alert` render helper | `agent_engine.py` `_v2_expiry_position_breakdown` ([:1466](backend/api/algo/agent_engine.py#L1466)) | `scan_positions()`, via `asyncio.to_thread` |
| `expiry-day-itm-auto-close` action | `actions_live.py` `_action_live_expiry_auto_close` ([:1774](backend/api/algo/actions_live.py#L1774)) | `scan_positions()`, via `asyncio.to_thread` ([:1842](backend/api/algo/actions_live.py#L1842)) |
| `expiry-mcx-risk-alert` condition | `grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py` ([:129](backend/api/algo/grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py#L129)) | `classify_from_context()` ([:172](backend/api/algo/grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py#L172)) → `classify_prepared()` |
| `expiry-nfo-risk-alert` condition | `grammar_tokens/scope_positions_expiring_today_nfo.py` ([:52](backend/api/algo/grammar_tokens/scope_positions_expiring_today_nfo.py#L52)) | None. A `qty != 0` filter ([:62-66](backend/api/algo/grammar_tokens/scope_positions_expiring_today_nfo.py#L62)) plus the generic `is_itm`/`is_future` metrics |

- **Same inputs, not the same data.** Agreement is pinned only when both paths get identical inputs.
  They do not get identical inputs in production. `scan_positions()` takes MCX spot from the nearest
  front-month FUT (`_fetch_underlying_ltps`). `classify_from_context()` reads `ctx.spot_prices`, which
  is matched to the option's own month. The NFO scope window is `≤1.5` days-to-expiry, while
  `scan_positions()` uses `expiry == today`. The NFO alert agrees with the engine's moneyness only by
  definition: `is_itm` (`intrinsic > 0`, [metric_is_itm.py:14](backend/api/algo/grammar_tokens/metric_is_itm.py#L14))
  equals the engine's ITM∪NTM union, given the same spot value. That is an argument from the
  definitions, not a parity test.
  - *The window gap applies to MCX too.* The MCX scope also starts from `_scope_positions_expiring_today()`
    ([scope_positions_expiring_today_mcx_unhedged.py:166](backend/api/algo/grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py#L166)).
    `classify_from_context()` does not re-filter by `expiry == today`. A T-1 leg can therefore be
    classified by the MCX alert that a same-moment `scan_positions()` would skip. Both risk alerts share
    this residual.
- **Empirical evidence.** `test_expiry_logic.py::test_scan_positions_and_classify_from_context_agree_on_needs_close`
  ([:507](backend/tests/test_expiry_logic.py#L507)) patches the engine's fetches, runs `scan_positions()`
  and `classify_from_context()` on the same rows, and asserts identical `needs_close` sets. It covers a
  synthetic long-CE/short-PE combo (no valid netting pair, flagged by both paths) and a lone unhedged
  ITM leg. The mirror test at [:567](backend/tests/test_expiry_logic.py#L567) covers a same-strike
  genuine hedge, which nets to zero on both paths. The guts case (long CE plus long PE at different ITM
  strikes; rule 3 nets it to zero) is tested only at resolver level:
  `test_scope_positions_expiring_today_mcx_unhedged.py::test_mcx_unhedged_nets_guts_position_old_heuristic_flagged`
  ([:161](backend/tests/grammar_tokens/test_scope_positions_expiring_today_mcx_unhedged.py#L161)). It is
  not a `scan_positions()` parity case. The synthetic-combo resolver case is at
  [:135](backend/tests/grammar_tokens/test_scope_positions_expiring_today_mcx_unhedged.py#L135).
- **Residuals, deliberately not fixed in this round.**
  - *Futures do not agree.* The engine uses an expiring future only as a netting partner, never as a
    `needs_close` candidate (`classify_from_context()`'s own docstring, [expiry.py:1063-1069](backend/api/algo/expiry.py#L1063)).
    `expiry-mcx-risk-alert`'s description still says "or is a future", which is now false for MCX.
    `expiry-nfo-risk-alert` still fires on `is_future`, while `expiry-day-preclose-alert` and
    `expiry-day-itm-auto-close` do not.
  - *Follow-up, 2026-11-12 — the MCX resolver now fails loud (operator decision: "fail loud").* An
    exception in the lazy import or in `classify_from_context()` used to return `[]`, a false
    all-clear on the one resolver the engine can least afford it. It now logs CRITICAL and returns
    every currently-expiring MCX row, so the condition evaluates as triggered
    ([scope_positions_expiring_today_mcx_unhedged.py:182-207](backend/api/algo/grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py#L182)).
    The CRITICAL is tagged `error` and carries no `self_alerted` flag or `alert_event`, so ERROR_AGENT's
    catch-all delivers it. This matches the engine's "never a false all-clear" rule. An unknown
    position is alerted on, not silently passed.
  - *The DSL column stays on the old heuristic.* `background.py`'s `is_unhedged`/`net_qty` columns still
    use `compute_mcx_ce_pe_net_groups()`, the crude sum. It disagrees with the engine on the two cases
    above. A custom agent reading those columns does not get the re-based classifier. Only the scope
    token does. The scope module's own docstring records this, at its lines 6-12 and 33-42.
- **Same-window consolidation.** Three alerts could fire within about a minute of each other on an
  expiry day, 30 minutes before close. Each now yields to the richer `expiry-day-preclose-alert`.
  - `market-preclose-nonmcx` ([agent_engine.py:3081](backend/api/algo/agent_engine.py#L3081)) gains
    `is_nse_expiry_today == 0` ([:3087](backend/api/algo/agent_engine.py#L3087)). This is **day-scoped**.
    On an NSE expiry day it never fires, not just inside the window. On a non-expiry day it fires as
    before. `is_nse_expiry_today` means a held NSE/NFO position expires today ([:1295](backend/api/algo/agent_engine.py#L1295)).
    It is not the exchange calendar.
  - `expiry-nfo-risk-alert` ([:2683](backend/api/algo/agent_engine.py#L2683)) and `expiry-mcx-risk-alert`
    ([:2699](backend/api/algo/agent_engine.py#L2699)) each gain
    `not{all[is_{exch}_expiry_today == 1, minutes_until_{exch}_close <= 30]}`. This is **window-scoped**.
    Each is quiet only inside its own exchange's 30-minute pre-close window on an expiry day. Otherwise
    it fires as before.
  - `market-preclose-mcx-v2` is deliberately untouched. `expiry-day-preclose-alert` covers both
    exchanges in one alert, so only the NSE-side generic reminder needed suppression.
  - One-time migration. `_AE_CONTENT_MATCHED_COND_MIGRATIONS` ([agent_engine.py:3348](backend/api/algo/agent_engine.py#L3348))
    records the exact pre-consolidation condition for each of the three rows.
    `_ae_apply_content_matched_cond_migration()` ([:3362](backend/api/algo/agent_engine.py#L3362)), called
    from `_ae_sync_existing_builtin()` ([:3448](backend/api/algo/agent_engine.py#L3448)), rewrites a row
    only when its stored conditions are byte-for-byte that shape. An operator-customised row is left alone.
  - Tests: `backend/tests/test_expiry_same_window_consolidation.py`. It covers suppression inside each
    window, firing outside it, firing on a non-expiry day, the unchanged `market-preclose-mcx-v2`, and
    the migration (exact match, customised row, unrelated slug).
  - *Known residual.* If an operator deactivates `expiry-day-preclose-alert`, the two risk alerts and
    `market-preclose-nonmcx` go silent in the affected window, with no fallback. A fallback would need
    cross-agent state, which was avoided on purpose.
- Invariant: inside its own 30-minute pre-close window, an expiry risk alert is quiet
  unconditionally in its own window. The suppression leaf never checks `expiry-day-preclose-alert`, so
  coverage in that window depends on the preclose alert being active. Outside the window it fires as before.
  The futures gap is the one place this round did not reach the classifier's full guarantee. The MCX
  resolver's exception path now fails loud, as described in the follow-up bullet above.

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

**Day P&L reference price by row type** (SUPERSEDED 2026-09, commit 93689676)

**Historical (do not reintroduce — documented here for incident prevention)**:

| Row type | Reference | Code path |
|---|---|---|
| New position today (oq=0) | entry_price (average_price) | Case 1 backstop: dcv = pnl |
| Open overnight position | prev_close | `(ltp − close_price) × oq` |
| Closed overnight (qty=0, oq>0) | prev_close | Case 2: `pnl − (close − avg) × oq` |
| Closed intraday (qty=0, oq=0) | entry_price → realised | Case 3 backstop: dcv = pnl |
| Holdings | daily_book.ltp (prior settlement, NOT COALESCE) | same as open overnight |

Replaced by unified baseline-diff formula (see "Frontend Day P&L SSOT" below).

**Day P&L formulas by position type — DO NOT CHANGE without explicit operator instruction — (SUPERSEDED 2026-09, commit 93689676)**

**Historical** (three per-state branch formulas, now replaced by single atomic formula):

| Position type | Day P&L formula | Notes |
|---|---|---|
| Overnight open (oq>0, qty>0) | `(ltp − close) × qty` | `close` = prior session settlement LTP |
| Closed overnight (oq>0, qty=0) | `(exit_price − close) × qty` | Case 2: `pnl − (close − avg) × oq`; requires `close > 0` |
| New today (oq=0, qty>0) | `(ltp − entry_price) × qty` | Case 1: dcv = broker pnl; no prior session close exists |

All cases handled by single formula (see "Frontend Day P&L SSOT" below).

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

**Day P&L formula + backstop** (SUPERSEDED 2026-09, commit 93689676)

**Historical** — Decomposed intraday formula (not used for Day P&L display after redesign):

Positions: `overnight_qty × (LTP − prev_close) + day_buy/sell legs`. Holdings: 
`broker.pnl − (close − cost) × opening_qty`. MCX guard: apply lot_size to intraday qty too. 

Backend `apply_day_change_backstop()` in `pnl_math.py` rescues three edge cases for 
**diagnostic/snapshot-reading purposes only** — Case 1 (new position), Case 2 (overnight 
position), and Case 3 (flat intraday). Still called by snapshot reader 
`positions.py:_apply_flat_row_hygiene()` for per-position edge-case fixes, but the day-change 
values it produces no longer feed account/symbol rollups or Pulse display. Replaced by 
baseline-diff formula (see "Frontend Day P&L SSOT" below).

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

**Historical per-position formulas (pre-2026-09)**: See "Day P&L reference price by row type" 
and "Day P&L formulas by position type" sections above (marked SUPERSEDED). The three-case 
branchy logic is now replaced by single atomic formula. Incidents 8474a17e (close==ltp guard 
removed — formula correct even at session open) and 1769cffc (short position oq check fixed 
to `oq !== 0`) informed the current design's simplicity.

**NavStrip Positions Expiry P&L (PE) pill shows `—` before first load, not `0` (2026-11-18, commit
`6d193ecf`)** — `_EMPTY_POSITIONS.total.exp_pnl`
([`portfolioStore.svelte.js:572`](frontend/src/lib/data/portfolioStore.svelte.js#L572)) defaulted to
`0`. Its sibling `day_pnl` on the same line was already `null` from the earlier real-money fix, but
`exp_pnl` was left out of scope then. A cold-start `0` rendered as a real money pill, which reads as a
confirmed-flat book when the figure is genuinely unknown. Fix: `exp_pnl: null`, so `fmtMoney` renders
`—`. `extrinsic` and `prev_mv` have no visible money-pill consumer and stay `0`. Guard assertion:
`portfolioAggregatesTriggers.test.js` (the `_EMPTY_POSITIONS.total` null check). Invariant: a
pre-load placeholder that renders through a visible money pill is `null`, never `0`.

**Holdings day P&L — COALESCE bug (FIXED 2026-09)** — Previously: `_override_stale_close_for_holdings` 
in `holdings.py` queried `COALESCE(daily_book.previous_close, ltp)` as ref_close; since `previous_close` 
is from Kite's stale BHAV-copy API, the epsilon check always passed → no patching → wrong day P&L. 
Fix (commit 93689676): query now uses `daily_book.ltp` directly (same pattern as positions fix). 
No more COALESCE fallback — holdings day P&L now computed from prior-settlement LTP per the 
"close_price / ltp invariant — DO NOT CHANGE" rule.

**NAV write-skip / force-write policy (2026-09, commits 89fa495b / 50d8784e / 436549f2)** — 
`write_nav_snapshot()` in `backend/api/algo/nav.py` now gates entirely on `snap["understated"]` 
(NOT the broader `errors` field, which includes correct-but-stale LKG substitutions and must NOT 
block writes). If understated and NOT forced: skip the write, return `skipped_write: True`, and 
`_run_nav_compute_once` retries. If understated AND forced (`force=True` passed once clock 
passes `target + _NAV_FORCE_GRACE`, a 10-minute module constant in `background.py`): check 
whether a `nav_daily` row ALREADY EXISTS for that date. If one does (e.g. an earlier clean cycle 
or interim snapshot), skip the forced write entirely — never downgrade an already-good row. 
Only when NO row exists for the day does a forced write proceed with a labeled `[FORCED after 
retry grace — value UNDERSTATED]` row. Invariant: an understated write can only fill a genuine 
gap, never regress an existing good/interim snapshot. Related API changes: `/api/auth/firm-nav` 
now caches + returns a `stale` flag; `/api/nav/by-account` masks `errors` for non-admin; 
`POST /api/nav/compute` returns `written: bool`. See `write_nav_snapshot`'s own docstring 
(nav.py, lines 937–1007) for the full reasoning and edge cases.

**Dismissible overlay layout and keyboard handling (2026-10-17, commits b1d5979d + 92d29cbe)** —
`PositionStrip.svelte`'s NavBreakdown popup (opened by clicking the P/M/C/H pills in the top NavStrip summary) had two structural defects in one investigation. (1) **Header/close-button placement**: the popup's header (containing the close button) and content were both children of the same element with `overflow-y: auto`, so tall content triggered a scrollbar that ate into the header's flex width, pushing the close button away from the panel's right edge — visually inconsistent with every other dark-theme popup in the app (which keep headers outside scrolling containers). Fixed: outer panel switched to `overflow: hidden` + flex column layout, with a new inner `.ps-bd-body` wrapper delegated to do the actual scrolling. (2) **Escape-key handling**: Escape registration lived as a raw `onkeydown` handler on a non-focusable `<div>` overlay, which can never actually receive keyboard focus or events; the popup couldn't be dismissed via Escape in real usage. Fixed: migrated to the shared `layerStack.js` Escape-stack coordinator (same pattern `PositionPinPicker.svelte` already uses), which listens once at the `document` capture phase independent of per-element focus. Invariant: (a) any dismissible overlay must keep its header/close-button OUTSIDE any element with `overflow-y: auto` (scrollbar gutter shrinks shared flex siblings), and (b) any dismissible overlay must register Escape via the shared `layerStack.js` coordinator via `pushLayer()/popLayer()`, never a raw per-element `onkeydown` on a non-focusable element.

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
| MCX lot-size overrides | `backend/api/routes/instruments.py` |
| Chart state (symbol, range, OHLCV) | `frontend/src/lib/data/chartStore.svelte.js` |
| Activity tab persistence | `frontend/src/lib/data/activityStore.svelte.js` |
| Order ticket prefill | `frontend/src/lib/stores.js` |
| Order reconcile / broker-truth check | `backend/api/routes/orders_helpers.py:get_broker_order_truth` / `apply_order_truth` (the accessor) + `backend/api/algo/order_poll.py` (`reconcile_row_and_followup`, `_task_order_poll`) |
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
