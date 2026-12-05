"""
SQLAlchemy async database setup — PostgreSQL.

Two databases on the same PostgreSQL server:
  - ramboq       (production — deploy_branch == 'main')
  - ramboq_dev   (development — any other branch)

Credentials from secrets.yaml: db_user, db_password.
The deploy_branch in backend_config.yaml determines which DB to use.
"""

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from backend.shared.helpers.utils import config, is_prod_branch, secrets
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


def _build_url() -> str:
    """
    Build the PostgreSQL URL from secrets.yaml + the resolved deploy branch.

    Uses `is_prod_branch()` (resolved once at `backend.shared.helpers.utils`
    import time from the committed YAML scalar cross-checked against the
    real on-disk install path / an explicit env override) rather than a raw
    `config.get("deploy_branch")` read — this is the exact scenario Sprint 1
    (D4) exists to protect: a lost server-side branch patch must never
    silently point dev at the prod database.
    """
    user     = secrets.get("db_user", "rambo_admin")
    password = secrets.get("db_password", "")
    host     = secrets.get("db_host", "localhost")
    port     = secrets.get("db_port", 5432)

    db_name = "ramboq" if is_prod_branch() else "ramboq_dev"

    url = f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{db_name}"
    logger.info(f"Database: PostgreSQL → {db_name} on {host}:{port}")
    return url


DATABASE_URL = _build_url()

engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    pool_size=5,
    max_overflow=10,
    pool_pre_ping=True,   # validate connections on checkout; prevents stale-conn errors after overnight idle
    pool_recycle=1800,    # recycle proactively every 30 min — before pgbouncer / server idle timeout
)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def _build_shared_url() -> str:
    """Build the PostgreSQL URL that always points to the shared `ramboq`
    database, regardless of which branch/env is running.

    Used exclusively for the `broker_accounts` table so that both the dev
    API and the prod API read and write the same set of broker credentials.
    All other tables (users, algo_orders, agents, ...) stay on the
    branch-local DB via the regular `async_session`.

    NOTE: broker_accounts schema changes (ALTER TABLE ... IF NOT EXISTS)
    still run against the branch-local DB via `init_db()` — those are
    idempotent no-ops on `ramboq_dev` and the real effective migration
    always lands first on `ramboq` (the shared table). Do NOT move
    broker_accounts DDL here; keep it in init_db so the prod DB gets it.

    NOTE: `_reload_connections` (brokers.py) calls `Connections.rebuild_from_db()`
    locally. When `RAMBOQ_USE_CONN_SERVICE=1` that path short-circuits and
    does NOT ping conn_service's `/rebuild` endpoint — conn_service sees the
    updated shared DB only on its next scheduled poll or manual restart.
    That is a pre-existing gap; surfaced here for operator awareness.
    """
    user     = secrets.get("db_user", "rambo_admin")
    password = secrets.get("db_password", "")
    host     = secrets.get("db_host", "localhost")
    port     = secrets.get("db_port", 5432)
    # Always `ramboq` — the shared broker-credentials database.
    url = f"postgresql+asyncpg://{user}:{password}@{host}:{port}/ramboq"
    logger.info("Shared broker DB: PostgreSQL -> ramboq on %s:%s", host, port)
    return url


_SHARED_DATABASE_URL = _build_shared_url()

# Separate engine/session for tables shared between dev and prod branches.
# Currently only `broker_accounts` uses this session. Sized conservatively
# (pool_size=3) because the shared DB sees half the write traffic of the
# main engine even in the worst case.
_shared_engine = create_async_engine(
    _SHARED_DATABASE_URL,
    echo=False,
    pool_size=3,
    max_overflow=5,
    pool_pre_ping=True,   # same rationale as primary engine
    pool_recycle=1800,
)
shared_async_session = async_sessionmaker(
    _shared_engine, class_=AsyncSession, expire_on_commit=False
)


# ---------------------------------------------------------------------------
# Dev-only, read-only cross-database session for `broker_pnl_history`
# (2026-11-29, operator-requested). Prod and dev each already run on an
# entirely separate PostgreSQL database (`ramboq` / `ramboq_dev`) on the
# SAME physical host — confirmed live: `ramboq_dev.broker_pnl_history`
# has 0 rows while `ramboq` carries the real Kite/Dhan backfill. The
# operator wants dev's "Historical Performance" / admin Tradebook+Ledger
# surfaces to read that real data LIVE from prod's own table, rather than
# duplicating or syncing it — the same "read the one real source of
# truth" shape the `broker_accounts` shared-DB mechanism above already
# uses, but for `broker_pnl_history` instead, and READ-ONLY (unlike
# `shared_async_session`, which is read-write `rambo_admin` and must
# NEVER be reused for this — see `PnlHistorySourceUnavailable` below).
#
# Network feasibility (confirmed via `ssh ramboq`, read-only checks, no
# server config touched): `pg_hba.conf` already has
#   host  all  all  127.0.0.1/32  scram-sha-256
# — maximally permissive (any role, any database, loopback TCP). Dev's
# own process already opens a cross-database connection to `ramboq` for
# `shared_async_session` above, over this exact rule. No `pg_hba.conf`
# or `postgresql.conf` edit, and no reload, is needed for a NEW role —
# only `CREATE ROLE ... ; GRANT CONNECT ON DATABASE ramboq ...; GRANT
# SELECT ON TABLE broker_pnl_history ...` on the server (see the ops
# runbook entry / operator-facing report for the exact commands — this
# repo never runs them itself).
#
# Three independent gates, ALL required, in `_pnl_history_cross_db_enabled()`:
#   1. HARDCODED structural exclusion: `deploy_branch == "main"` (prod)
#      returns False unconditionally, before any config/flag is even
#      read. This is NOT delegated to `is_enabled()` — that helper's
#      `cap_in_prod.<cap>` defaults to True-on-main when the key is
#      absent, which is the wrong default for a mechanism this
#      sensitive. A misconfigured `cap_in_prod` dict (or a future
#      accidental copy-paste of a dev config block onto a prod server)
#      can therefore never activate this on prod, because prod's
#      branch check short-circuits before that dict is even consulted.
#   2. Explicit dev opt-in: `cap_in_dev.pnl_history_read_from_prod: true`
#      in backend_config.yaml — the SAME `cap_in_dev` dict `is_enabled()`
#      reads, deliberately NOT routed through `is_enabled()` itself
#      (which also checks a DB `notifications.*` override first — an
#      unrelated mechanism that could misfire here). `cap_in_dev` is
#      preserved by `deploy.sh`'s config-merge step across every deploy
#      (see that script's own comment), so this survives a `git reset
#      --hard` the same way `cap_in_prod`/`cap_in_dev` always have.
#      Defaults OFF (absent key / False), matching `cap_in_dev`'s own
#      "dev opt-in" convention everywhere else in this codebase.
#   3. Read-only credentials present in `secrets.yaml`
#      (`pnl_history_ro_db_user` / `pnl_history_ro_db_password`) AND that
#      role is NOT the same as `db_user` — a pasted-in `rambo_admin`
#      credential in the read-only slot would silently defeat the whole
#      read-only guarantee, so it is refused outright (logged CRITICAL).
#
# Even with all three gates passed, `_pnl_ro_self_check()` empirically
# verifies (via `has_table_privilege(...)`) that the configured role
# genuinely cannot write to `broker_pnl_history`, once per process, on
# first real use — never trusting configuration alone for a real-money
# P&L table. Any failure — self-check, connection, schema drift (dev
# code querying a column prod's schema doesn't have yet) — raises
# `PnlHistorySourceUnavailable`; callers MUST map that to an explicit
# "unavailable" response (HTTP 503), never a silent fall-back to dev's
# own (empty) local table, which would read as a false "no history"
# (this codebase's missing-vs-zero convention).
# ---------------------------------------------------------------------------

class PnlHistorySourceUnavailable(RuntimeError):
    """Raised when the dev→prod read-only cross-database session for
    `broker_pnl_history` cannot be used — any of: the self-check found
    write privilege, a connection/auth failure, a timeout, or a schema
    mismatch (dev-branch code selecting a column prod's DB doesn't have
    yet — see the module-level comment above `shared_async_session`'s
    dev-only sibling for the deploy-coupling this implies).

    Callers (route handlers) MUST map this to an explicit "unavailable"
    HTTP response (503) — never silently fall back to the local,
    structurally-empty-on-dev table, and never return `0`/`[]` as if it
    were a confirmed answer."""


class _PnlHistoryReadOnlySession(AsyncSession):
    """`AsyncSession` subclass used ONLY by the dev→prod read-only
    sessionmaker (`_build_pnl_history_ro_sessionmaker()`) — never by the
    local `async_session` / `shared_async_session` above.

    A query-time failure against the prod source — a dropped connection,
    a Postgres restart on prod, a schema-drift `ProgrammingError`
    (dev-branch code selecting a column prod's own DB doesn't have yet),
    or the `command_timeout` connect_arg firing mid-query — would
    otherwise surface as a raw, unmapped `DBAPIError`/`OSError`/
    `TimeoutError` from inside a route's `async with session_factory()
    as s: ... await s.execute(...)` block. `resolve_pnl_history_session_
    factory()`'s own try/except covers only building the engine and the
    ONE-TIME self-check that runs before this class's first real query —
    it cannot see a failure on the 2nd, 100th, or 1000th query, long
    after the self-check has already passed. Wrapping `execute()` here
    is the one place that catches every later query, for every caller,
    without a second 503-mapping mechanism at each call site.

    The LOCAL `async_session`/`shared_async_session` are deliberately
    NEVER given this class — a real local-database error must still
    propagate as itself, not be reclassified as a prod-source issue."""

    async def execute(self, *args, **kwargs):
        from sqlalchemy.exc import DBAPIError

        try:
            return await super().execute(*args, **kwargs)
        except PnlHistorySourceUnavailable:
            raise
        except (DBAPIError, OSError, TimeoutError) as e:
            logger.error("[PNL-HISTORY-RO] query against prod failed: %s", e)
            raise PnlHistorySourceUnavailable(
                f"prod broker_pnl_history query failed: {e}"
            ) from e


_PNL_CROSS_DB_ENABLED: "bool | None" = None
_pnl_ro_engine = None
_pnl_ro_sessionmaker = None
_pnl_ro_self_check_done = False


def _pnl_history_cross_db_enabled() -> bool:
    """The three gates described above. Memoised after the first call —
    `deploy_branch`/`cap_in_dev`/secrets are all static for the life of
    a process (a deploy always restarts the process), so re-deriving
    this on every call would be pure overhead, never a different answer
    within one process lifetime."""
    global _PNL_CROSS_DB_ENABLED
    if _PNL_CROSS_DB_ENABLED is not None:
        return _PNL_CROSS_DB_ENABLED

    if config.get("deploy_branch") == "main":
        _PNL_CROSS_DB_ENABLED = False
        return False

    caps = config.get("cap_in_dev") or {}
    if not isinstance(caps, dict) or not caps.get("pnl_history_read_from_prod", False):
        _PNL_CROSS_DB_ENABLED = False
        return False

    ro_user = secrets.get("pnl_history_ro_db_user")
    ro_password = secrets.get("pnl_history_ro_db_password")
    if not ro_user or not ro_password:
        logger.warning(
            "[PNL-HISTORY-RO] cap_in_dev.pnl_history_read_from_prod is set but "
            "pnl_history_ro_db_user/pnl_history_ro_db_password are missing from "
            "secrets.yaml -- falling back to the local database."
        )
        _PNL_CROSS_DB_ENABLED = False
        return False

    if ro_user == secrets.get("db_user", "rambo_admin"):
        logger.critical(
            "[PNL-HISTORY-RO] pnl_history_ro_db_user is the same role as db_user "
            "-- refusing to activate the cross-database read path (this would "
            "silently defeat the read-only guarantee)."
        )
        _PNL_CROSS_DB_ENABLED = False
        return False

    _PNL_CROSS_DB_ENABLED = True
    return True


def _build_pnl_history_ro_sessionmaker():
    """Builds (once, lazily — never at import time, never on prod) the
    engine/sessionmaker for the dev→prod read-only connection. Small
    pool: this is a narrow admin-page reporting surface, not a hot
    path. `connect_args` carries a short connect timeout + a 15s
    statement timeout so a stuck prod-side connection degrades this one
    dev feature quickly rather than hanging a request; `application_name`
    makes the connection identifiable in `pg_stat_activity` on prod."""
    global _pnl_ro_engine, _pnl_ro_sessionmaker
    if _pnl_ro_sessionmaker is not None:
        return _pnl_ro_sessionmaker

    ro_user     = secrets.get("pnl_history_ro_db_user")
    ro_password = secrets.get("pnl_history_ro_db_password")
    host        = secrets.get("db_host", "localhost")
    port        = secrets.get("db_port", 5432)
    url = f"postgresql+asyncpg://{ro_user}:{ro_password}@{host}:{port}/ramboq"

    logger.warning(
        "[PNL-HISTORY-RO] activating cross-database READ-ONLY session to "
        "prod `ramboq.broker_pnl_history` for this dev process."
    )
    _pnl_ro_engine = create_async_engine(
        url,
        echo=False,
        pool_size=2,
        max_overflow=2,
        pool_pre_ping=True,
        pool_recycle=1800,
        connect_args={
            "timeout": 5,
            "command_timeout": 15,
            "server_settings": {"application_name": "ramboq_dev_pnl_ro"},
        },
    )
    _pnl_ro_sessionmaker = async_sessionmaker(
        _pnl_ro_engine, class_=_PnlHistoryReadOnlySession, expire_on_commit=False
    )
    return _pnl_ro_sessionmaker


async def _pnl_ro_self_check(factory) -> None:
    """Empirical, not configuration-trusting: asks Postgres itself
    whether the configured role can (a) genuinely read the table and
    (b) cannot write to it. Runs once per process (gated by
    `_pnl_ro_self_check_done` in the caller) on first real use, not at
    import/startup, since it needs a live connection and an event loop.

    This check alone cannot catch every later failure (a prod restart,
    a schema-drift column mismatch, a mid-query timeout) — those are
    caught per-query by `_PnlHistoryReadOnlySession.execute()` above,
    on every call, not just this first one."""
    from sqlalchemy import text

    async with factory() as session:
        can_select = bool((await session.execute(
            text(
                "SELECT has_table_privilege(current_user, "
                "'public.broker_pnl_history', 'SELECT')"
            )
        )).scalar())
        if not can_select:
            logger.critical(
                "[PNL-HISTORY-RO] configured pnl_history_ro role CANNOT SELECT "
                "from broker_pnl_history -- the GRANT is missing or wrong."
            )
            raise PnlHistorySourceUnavailable(
                "configured pnl_history_ro role has no SELECT privilege on "
                "broker_pnl_history."
            )

        result = await session.execute(
            text(
                "SELECT has_table_privilege(current_user, "
                "'public.broker_pnl_history', 'INSERT,UPDATE,DELETE,TRUNCATE')"
            )
        )
        can_write = bool(result.scalar())
    if can_write:
        logger.critical(
            "[PNL-HISTORY-RO] configured pnl_history_ro role CAN WRITE to "
            "broker_pnl_history -- refusing to use it."
        )
        raise PnlHistorySourceUnavailable(
            "configured pnl_history_ro role has write privilege on "
            "broker_pnl_history -- refusing to use it for the cross-database "
            "read path."
        )


async def resolve_pnl_history_session_factory():
    """The ONE place that decides whether a `BrokerPnlHistory` reader
    should use the dev→prod cross-database read-only factory. Returns
    that factory when all three gates above pass (always False on
    prod); otherwise returns `None`.

    Deliberately returns `None`, NOT this module's own `async_session`,
    when disabled. `pnl_history.py` and `routes/history.py` each import
    `async_session` differently — `pnl_history.py` re-imports it fresh
    INSIDE each function body (so it already sees a monkeypatched
    `backend.api.database.async_session`), while `routes/history.py`
    binds it ONCE at module import time into its own `history.py`
    namespace (so tests monkeypatch `history.async_session` directly,
    per that file's own `console_session_factory` fixture comment — "
    patching the attribute on the original `backend.api.database`
    module has no effect on the already-bound name in `history`'s
    namespace"). If THIS function returned `database.async_session`
    directly, it would silently read the WRONG (unpatched) reference
    for any caller that relies on its own locally-bound name — exactly
    the bug this `None` contract avoids. Each caller falls back to
    its OWN appropriate local `async_session` reference.

    Raises `PnlHistorySourceUnavailable` on a self-check failure,
    connection error, or any other exception building/using the
    cross-database path -- callers must map this to an explicit
    "unavailable" response, never a silent empty-table fallback."""
    global _pnl_ro_self_check_done

    if not _pnl_history_cross_db_enabled():
        return None

    try:
        factory = _build_pnl_history_ro_sessionmaker()
        if not _pnl_ro_self_check_done:
            await _pnl_ro_self_check(factory)
            _pnl_ro_self_check_done = True
        return factory
    except PnlHistorySourceUnavailable:
        raise
    except Exception as e:
        logger.error("[PNL-HISTORY-RO] cross-database session unavailable: %s", e)
        raise PnlHistorySourceUnavailable(
            f"prod broker_pnl_history source unavailable: {e}"
        ) from e


class Base(DeclarativeBase):
    pass


async def _migrate_rename_kite_console_pnl_sync_to_broker_pnl_history(conn) -> None:
    """Renames `kite_console_pnl_sync` -> `broker_pnl_history` IN PLACE
    (2026-11-28), preserving every existing row (prod carries real Kite
    Console P&L/tradebook/ledger history — this is a live-data table
    rename, never a drop-and-recreate).

    MUST run BEFORE `_migrate_create_tables()`'s `Base.metadata.
    create_all()`, and therefore is called first, standalone, before
    `init_db()`'s normal `_migrate_create_tables(conn)` call — not added
    to the ordered list further down this file. The model's
    `__tablename__` is now `broker_pnl_history`. If `create_all` ran
    first, it would see no table named `broker_pnl_history` yet and
    CREATE A BRAND NEW EMPTY ONE under that name, while every historical
    row sat orphaned forever under the old name — `create_all`'s own
    `checkfirst=True` only skips a table it already finds BY NAME; it
    never renames or merges an existing table with different content.

    Four states, explicitly:
      - old table only            -> rename it (the normal/expected case
                                      on an already-deployed prod/dev DB).
      - new table only            -> no-op (already renamed on a prior
                                      boot, or a genuinely fresh DB where
                                      `create_all` will create it next).
      - neither exists            -> no-op (fresh DB; `create_all` creates
                                      `broker_pnl_history` next).
      - BOTH exist                -> logs CRITICAL and touches NOTHING.
                                      This should never happen in normal
                                      operation; a human must resolve it.
                                      Silently dropping/merging either
                                      table here would risk destroying
                                      real P&L/tradebook/ledger history.

    Index/constraint renames (`ALTER INDEX ... RENAME TO` /
    `ALTER TABLE ... RENAME CONSTRAINT ... TO ...`) run AFTER the table
    rename succeeds, each inside its OWN SAVEPOINT (`conn.begin_nested()`)
    — cosmetic-only (the one UPSERT in this table, `ingest_rows()`'s
    `on_conflict_do_update`, matches by `index_elements=[...]` column
    list, not by constraint name, so a stale index/constraint name can
    never break that upsert), so a failure here is rolled back to its
    own savepoint and does not abort the table rename itself (already
    committed to the surrounding transaction's work so far) or any
    later migration in `init_db()`'s same `engine.begin()` transaction.

    A bare try/except around a statement with NO savepoint would NOT be
    enough here — Postgres marks the WHOLE enclosing transaction
    "aborted" the instant any one statement fails, and catching the
    Python exception does not clear that server-side state. Every
    subsequent statement in THIS function's loop, and every later
    migration function called from the same `engine.begin()` block in
    `init_db()`, would then also fail with "current transaction is
    aborted", crashing startup on every restart. A SAVEPOINT scopes the
    abort to just that one nested block; `ROLLBACK TO SAVEPOINT` (what
    `begin_nested()`'s own `__aexit__` issues on an exception) clears it
    and lets the OUTER transaction continue normally.

    `_migrate_kite_console_pnl_sync_columns`/`_migrate_kite_console_pnl_sync_broker`
    (further down this file) run AFTER `_migrate_create_tables` in
    `init_db()`'s normal ordered list, i.e. AFTER this function has
    already renamed the table — their own `ALTER TABLE` targets were
    updated to `broker_pnl_history` in the same change that added this
    function, so they are not stale."""
    from sqlalchemy import text

    old_name, new_name = "kite_console_pnl_sync", "broker_pnl_history"

    async def _table_exists(name: str) -> bool:
        result = await conn.execute(text(
            "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_name = :t)"
        ), {"t": name})
        return bool(result.scalar())

    old_exists = await _table_exists(old_name)
    new_exists = await _table_exists(new_name)

    if old_exists and new_exists:
        logger.critical(
            "[MIGRATION] both %s and %s exist — refusing to rename or "
            "merge them automatically. This table holds real broker "
            "P&L/tradebook/ledger history; a human must reconcile these "
            "two tables manually before this migration can proceed.",
            old_name, new_name,
        )
        return
    if not old_exists:
        # Either already renamed on a prior boot, or a genuinely fresh
        # DB where create_all() will create `new_name` next. Nothing to do.
        return

    # old_exists and not new_exists -> the normal, expected rename.
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(f"ALTER TABLE {old_name} RENAME TO {new_name}"))
    logger.info("[MIGRATION] renamed %s -> %s", old_name, new_name)

    for stmt in (
        f"ALTER TABLE {new_name} RENAME CONSTRAINT "
        "uq_kite_console_pnl_sync_account_type_key "
        "TO uq_broker_pnl_history_account_type_key",
        "ALTER INDEX IF EXISTS ix_kite_console_pnl_sync_account_segment "
        "RENAME TO ix_broker_pnl_history_account_segment",
        "ALTER INDEX IF EXISTS ix_kite_console_pnl_sync_symbol "
        "RENAME TO ix_broker_pnl_history_symbol",
        "ALTER INDEX IF EXISTS ix_kite_console_pnl_sync_expiry "
        "RENAME TO ix_broker_pnl_history_expiry",
        "ALTER INDEX IF EXISTS ix_kite_console_pnl_sync_root "
        "RENAME TO ix_broker_pnl_history_root",
        "ALTER INDEX IF EXISTS ix_kite_console_pnl_sync_broker "
        "RENAME TO ix_broker_pnl_history_broker",
    ):
        try:
            async with conn.begin_nested():
                await conn.execute(text(stmt))
        except Exception as e:
            # `begin_nested()`'s own __aexit__ already issued
            # `ROLLBACK TO SAVEPOINT` on this exception, so the outer
            # transaction (the table rename above, and every later
            # migration in init_db()'s same engine.begin() block) is
            # NOT left in Postgres's "aborted" state — only this one
            # cosmetic statement is undone.
            logger.warning(
                "[MIGRATION] cosmetic index/constraint rename skipped "
                "(table rename itself already succeeded): %s — %s",
                stmt, e,
            )


async def _migrate_create_tables(conn) -> None:
    """Create all branch-local tables via metadata.create_all (idempotent)."""
    from backend.api.models import (  # noqa: F401 — ensure model registered
        User, Agent, AgentEvent, AlgoOrderEvent, MarketReport, MarketOutlook,
        NewsHeadline,
        GrammarToken, Setting, DailyBook, Watchlist, WatchlistItem, VisitorLog,
        CodeMetricsSnapshot, MarketLifecycleEvent, MarketHoliday,
        MarketSpecialSession, BrokerAccount, PerfSnapshot, AppMessage,
        ExchangeSchedule, TickerCalendarVerdict, BrokerPnlHistory,
        FoEntryBaseline,
    )
    from sqlalchemy import text
    _branch_local_tables = [
        t for t in Base.metadata.sorted_tables
        if t.name != BrokerAccount.__tablename__
    ]
    await conn.run_sync(
        lambda sync_conn: Base.metadata.create_all(
            sync_conn, tables=_branch_local_tables, checkfirst=True,
        )
    )


async def _migrate_algo_orders_base(conn) -> None:
    """Idempotent column + index additions for algo_orders (base slice)."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS mode VARCHAR(8) "
        "NOT NULL DEFAULT 'live'"
    ))
    await conn.execute(text(
        "UPDATE algo_orders SET mode = 'sim' WHERE mode = 'test'"
    ))
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS agent_id INTEGER "
        "REFERENCES agents(id)"
    ))
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS strategy_id INTEGER "
        "REFERENCES strategies(id) ON DELETE SET NULL"
    ))
    for stmt in (
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_agent_id ON algo_orders (agent_id)",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_mode ON algo_orders (mode)",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_status ON algo_orders (status)",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_created_at ON algo_orders (created_at)",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_broker_order_id ON algo_orders (broker_order_id)",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_strategy_id ON algo_orders (strategy_id)",
        "CREATE INDEX IF NOT EXISTS ix_algo_order_events_order_id ON algo_order_events (order_id)",
        "CREATE INDEX IF NOT EXISTS ix_agent_events_agent_id ON agent_events (agent_id)",
        "CREATE INDEX IF NOT EXISTS ix_agent_events_timestamp ON agent_events (timestamp)",
        "CREATE INDEX IF NOT EXISTS ix_daily_book_date ON daily_book (date)",
        "CREATE INDEX IF NOT EXISTS ix_daily_book_date_account ON daily_book (date, account)",
        "CREATE INDEX IF NOT EXISTS ix_daily_book_date_segment ON daily_book (date, segment)",
    ):
        await conn.execute(text(stmt))


async def _migrate_agent_events_rename(conn) -> None:
    """One-shot rename of agent_events.test_mode → sim_mode (idempotent)."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE agent_events ADD COLUMN IF NOT EXISTS sim_mode BOOLEAN "
        "NOT NULL DEFAULT FALSE"
    ))
    await conn.execute(text("""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM information_schema.columns
                     WHERE table_name='agent_events' AND column_name='test_mode') THEN
            UPDATE agent_events SET sim_mode = test_mode WHERE sim_mode = FALSE AND test_mode = TRUE;
            ALTER TABLE agent_events DROP COLUMN test_mode;
          END IF;
        END$$;
    """))


async def _migrate_agents_columns(conn) -> None:
    """Add lifespan, trade_mode, tier/topic, debounce, tags columns to agents."""
    from sqlalchemy import text
    for stmt in (
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS lifespan_type VARCHAR(16) "
        "NOT NULL DEFAULT 'persistent'",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS lifespan_max_fires INTEGER",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS "
        "lifespan_expires_at TIMESTAMP WITH TIME ZONE",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS trade_mode VARCHAR(8) "
        "NOT NULL DEFAULT 'paper'",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS tier VARCHAR(16) "
        "NOT NULL DEFAULT 'medium'",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS topic VARCHAR(64) "
        "NOT NULL DEFAULT 'general'",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS digest_window_sec "
        "INTEGER NOT NULL DEFAULT 30",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS debounce_minutes "
        "INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS condition_first_true_at "
        "TIMESTAMP WITH TIME ZONE",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS tags JSONB "
        "NOT NULL DEFAULT '[]'::jsonb",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS blackout_windows JSONB "
        "NOT NULL DEFAULT '[]'::jsonb",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS long_name "
        "VARCHAR(256)",
    ):
        await conn.execute(text(stmt))


async def _migrate_users_columns(conn) -> None:
    """Add user-management v2 columns and collapse is_super → role='designated'."""
    from sqlalchemy import text
    for stmt in (
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified BOOLEAN "
        "NOT NULL DEFAULT FALSE",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version INTEGER "
        "NOT NULL DEFAULT 1",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS suspended_at "
        "TIMESTAMP WITH TIME ZONE",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS terminated_at "
        "TIMESTAMP WITH TIME ZONE",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS receive_alerts BOOLEAN "
        "NOT NULL DEFAULT FALSE",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS must_change_password BOOLEAN "
        "NOT NULL DEFAULT FALSE",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS assigned_accounts JSONB "
        "NOT NULL DEFAULT '[]'::jsonb",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS assigned_strategies JSONB "
        "NOT NULL DEFAULT '[]'::jsonb",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS compliance_designated BOOLEAN "
        "NOT NULL DEFAULT FALSE",
    ):
        await conn.execute(text(stmt))
    await conn.execute(text("""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM information_schema.columns
                     WHERE table_name='users' AND column_name='is_super') THEN
            UPDATE users SET role = 'designated' WHERE is_super = true;
            ALTER TABLE users DROP COLUMN is_super;
          END IF;
        END$$;
    """))
    await conn.execute(text("""
        UPDATE users SET role = 'partner'
        WHERE role IS NULL
           OR role = '';
    """))


async def _migrate_audit_and_request(conn) -> None:
    """Add audit_log.category and algo_orders.request_id columns + indexes."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS category VARCHAR(32)"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_audit_log_category "
        "ON audit_log (category)"
    ))
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS request_id VARCHAR(36)"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_request_id "
        "ON algo_orders (request_id)"
    ))
    # `ix_algo_orders_trail_stop` removed (Bracket/Template-GTT removal,
    # T3.6, 2026-11) — a partial index on `algo_orders (mode, status)
    # WHERE attached_gtts_json IS NOT NULL`. It served `_task_trail_stop`,
    # removed in T3.2; `attached_gtts_json` itself is dropped below, so
    # creating an index predicated on it would raise on a future boot.
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_news_headlines_published_at "
        "ON news_headlines (published_at DESC)"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_strategy_lots_open "
        "ON strategy_lots (strategy_id, account, symbol, side, remaining_qty, opened_at)"
    ))
    await conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_investor_events_user_bootstrap "
        "ON investor_events (user_id) WHERE event_type = 'bootstrap'"
    ))


async def _migrate_slice_g(conn) -> None:
    """Slice G — FK ondelete + missing-index fixes (Jun 2026)."""
    from sqlalchemy import text
    # G1 — agent_events.agent_id → ON DELETE CASCADE
    for stmt in (
        "ALTER TABLE agent_events DROP CONSTRAINT IF EXISTS agent_events_agent_id_fkey",
        "ALTER TABLE agent_events ADD CONSTRAINT agent_events_agent_id_fkey "
        "FOREIGN KEY (agent_id) REFERENCES agents(id) ON DELETE CASCADE",
    ):
        await conn.execute(text(stmt))
    # G2 — fix uq_watchlist_global_pinned predicate shape
    await conn.execute(text("DROP INDEX IF EXISTS uq_watchlist_global_pinned"))
    await conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_watchlist_global_pinned "
        "ON watchlists (name) WHERE is_global = true"
    ))
    # G3 — sim_iterations.parent_run_id self-FK → ON DELETE SET NULL
    for stmt in (
        "ALTER TABLE sim_iterations DROP CONSTRAINT IF EXISTS sim_iterations_parent_run_id_fkey",
        "ALTER TABLE sim_iterations ADD CONSTRAINT sim_iterations_parent_run_id_fkey "
        "FOREIGN KEY (parent_run_id) REFERENCES sim_iterations(id) ON DELETE SET NULL",
    ):
        await conn.execute(text(stmt))
    # G4 — daily_book (kind, date) composite
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_daily_book_kind_date "
        "ON daily_book (kind, date)"
    ))
    # G5 — algo_events.algo_order_id FK + index
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_algo_events_algo_order_id "
        "ON algo_events (algo_order_id)"
    ))
    for stmt in (
        "ALTER TABLE algo_events DROP CONSTRAINT IF EXISTS algo_events_algo_order_id_fkey",
        "ALTER TABLE algo_events ADD CONSTRAINT algo_events_algo_order_id_fkey "
        "FOREIGN KEY (algo_order_id) REFERENCES algo_orders(id) ON DELETE SET NULL",
    ):
        await conn.execute(text(stmt))
    # G6 — InvestorEvent / InvestorToken / ResearchThread created_by FKs
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_investor_events_created_by "
        "ON investor_events (created_by)"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_investor_tokens_created_by "
        "ON investor_tokens (created_by)"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_research_threads_created_by_user_id "
        "ON research_threads (created_by_user_id)"
    ))
    for stmt in (
        "ALTER TABLE investor_events DROP CONSTRAINT IF EXISTS investor_events_created_by_fkey",
        "ALTER TABLE investor_events ADD CONSTRAINT investor_events_created_by_fkey "
        "FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL",
        "ALTER TABLE investor_tokens DROP CONSTRAINT IF EXISTS investor_tokens_created_by_fkey",
        "ALTER TABLE investor_tokens ADD CONSTRAINT investor_tokens_created_by_fkey "
        "FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL",
    ):
        await conn.execute(text(stmt))
    # G7 — AlgoOrder.engine / .exchange server_default
    for stmt in (
        "ALTER TABLE algo_orders ALTER COLUMN engine SET DEFAULT 'manual'",
        "ALTER TABLE algo_orders ALTER COLUMN exchange SET DEFAULT 'NFO'",
    ):
        await conn.execute(text(stmt))


async def _migrate_slice_l(conn) -> None:
    """Slice L — defect cleanup (Jun 2026): agent_id FK + user_id FK ondelete chain."""
    from sqlalchemy import text
    # L2 — algo_orders.agent_id FK → ON DELETE SET NULL
    for stmt in (
        "ALTER TABLE algo_orders DROP CONSTRAINT IF EXISTS algo_orders_agent_id_fkey",
        "ALTER TABLE algo_orders ADD CONSTRAINT algo_orders_agent_id_fkey "
        "FOREIGN KEY (agent_id) REFERENCES agents(id) ON DELETE SET NULL",
    ):
        await conn.execute(text(stmt))
    # L3 — user_id FK ondelete chain for 4 tables
    for stmt in (
        "ALTER TABLE monthly_statements DROP CONSTRAINT IF EXISTS monthly_statements_user_id_fkey",
        "ALTER TABLE monthly_statements ADD CONSTRAINT monthly_statements_user_id_fkey "
        "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE",
        "ALTER TABLE investor_events DROP CONSTRAINT IF EXISTS investor_events_user_id_fkey",
        "ALTER TABLE investor_events ADD CONSTRAINT investor_events_user_id_fkey "
        "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT",
        "ALTER TABLE investor_tokens DROP CONSTRAINT IF EXISTS investor_tokens_user_id_fkey",
        "ALTER TABLE investor_tokens ADD CONSTRAINT investor_tokens_user_id_fkey "
        "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE",
        "ALTER TABLE auth_tokens DROP CONSTRAINT IF EXISTS auth_tokens_user_id_fkey",
        "ALTER TABLE auth_tokens ADD CONSTRAINT auth_tokens_user_id_fkey "
        "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE",
    ):
        await conn.execute(text(stmt))


async def _migrate_slice_m(conn) -> None:
    """Slice M — perf indexes + basket-order columns (Jun 2026).

    Four statements that used to live in this tuple (the
    `algo_orders.template_id` ADD COLUMN + its FK + index, and
    `algo_orders.attached_gtts_json`/`template_overrides_json` ADD
    COLUMN) and three that targeted `order_templates`
    (`tp_order_type`/`tp_scales_json`/`sl_trail_pct`) were removed
    (Bracket/Template-GTT removal, T3.6, 2026-11) — the columns/table
    they added are dropped by
    `_migrate_drop_order_templates_and_bracket_columns` below. Every
    other statement in this function is unrelated and unchanged."""
    from sqlalchemy import text
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_basket_tag "
        "ON algo_orders (basket_tag) WHERE basket_tag IS NOT NULL"
    ))
    for stmt in (
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_account "
        "ON algo_orders (account)",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_symbol "
        "ON algo_orders (symbol)",
    ):
        await conn.execute(text(stmt))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_agent_events_simmode_agent_ts "
        "ON agent_events (sim_mode, agent_id, timestamp DESC)"
    ))
    for stmt in (
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS target_pct DOUBLE PRECISION",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS target_abs DOUBLE PRECISION",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS parent_order_id INTEGER "
        "REFERENCES algo_orders(id)",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS basket_tag VARCHAR(64)",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_parent_order_id "
        "ON algo_orders (parent_order_id)",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS current_limit DOUBLE PRECISION",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS product "
        "VARCHAR(8) NOT NULL DEFAULT 'NRML'",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS filled_quantity "
        "INTEGER NOT NULL DEFAULT 0",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_mode_status "
        "ON algo_orders (mode, status)",
        "CREATE INDEX IF NOT EXISTS ix_daily_book_kind_acct_sym_captured "
        "ON daily_book (kind, account, symbol, captured_at)",
    ):
        await conn.execute(text(stmt))


async def _migrate_grammar_source_and_schema_version(conn) -> None:
    """Idempotent: token source location and the agent rule-format version.

    The final statement (`algo_orders.template_hold_override` ADD
    COLUMN) was removed (Bracket/Template-GTT removal, T3.6, 2026-11) —
    that column is dropped by
    `_migrate_drop_order_templates_and_bracket_columns` below."""
    from sqlalchemy import text
    await conn.execute(text("ALTER TABLE grammar_tokens ADD COLUMN IF NOT EXISTS source JSONB"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS schema_version INTEGER NOT NULL DEFAULT 1"
    ))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT 'cycle'"
    ))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS seed_version INTEGER NOT NULL DEFAULT 0"
    ))


async def _migrate_log_events(conn) -> None:
    """GIN index on log_events.tags so tag filters stay fast (create_all does not add it)."""
    from sqlalchemy import text
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_log_events_tags ON log_events USING GIN (tags)"
    ))


async def _migrate_order_hold(conn) -> None:
    """Idempotent hold-state column for algo_orders (see order_hold.py)."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS hold_json TEXT"
    ))


async def _migrate_watchlist_global(conn) -> None:
    """Watchlist shared-global + item alias migration."""
    from sqlalchemy import text
    for stmt in (
        "ALTER TABLE watchlists ADD COLUMN IF NOT EXISTS is_global BOOLEAN "
        "NOT NULL DEFAULT FALSE",
        "ALTER TABLE watchlists ALTER COLUMN user_id DROP NOT NULL",
        "ALTER TABLE watchlist_items ADD COLUMN IF NOT EXISTS alias VARCHAR(64)",
    ):
        await conn.execute(text(stmt))


async def _migrate_slice_q(conn) -> None:
    """Slice Q — FK ondelete edges (Jun 2026)."""
    from sqlalchemy import text
    # Q5a — algo_orders.parent_order_id → ON DELETE SET NULL
    for stmt in (
        "ALTER TABLE algo_orders DROP CONSTRAINT IF EXISTS algo_orders_parent_order_id_fkey",
        "ALTER TABLE algo_orders ADD CONSTRAINT algo_orders_parent_order_id_fkey "
        "FOREIGN KEY (parent_order_id) REFERENCES algo_orders(id) ON DELETE SET NULL",
    ):
        await conn.execute(text(stmt))
    # Q5b — algo_order_events.order_id → ON DELETE CASCADE
    for stmt in (
        "ALTER TABLE algo_order_events DROP CONSTRAINT IF EXISTS algo_order_events_order_id_fkey",
        "ALTER TABLE algo_order_events ADD CONSTRAINT algo_order_events_order_id_fkey "
        "FOREIGN KEY (order_id) REFERENCES algo_orders(id) ON DELETE CASCADE",
    ):
        await conn.execute(text(stmt))


async def _migrate_slice_s6_watchlist_fk(conn) -> None:
    """S6 — watchlists.user_id FK → ON DELETE SET NULL (wrapped, ownership may vary)."""
    from sqlalchemy import text
    try:
        for stmt in (
            "ALTER TABLE watchlists DROP CONSTRAINT IF EXISTS watchlists_user_id_fkey",
            "ALTER TABLE watchlists ADD CONSTRAINT watchlists_user_id_fkey "
            "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL",
        ):
            await conn.execute(text(stmt))
    except Exception as _wl_err:
        logger.warning(
            "init_db: watchlists FK migration skipped — %s", _wl_err
        )


async def _migrate_slice_r6_indexes(conn) -> None:
    """R6a/b/c — index migrations wrapped for ownership-drift resilience."""
    from sqlalchemy import text
    _index_migrations = (
        "DROP INDEX IF EXISTS ix_agent_events_sim_mode",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_impersonation_active "
        "ON impersonation_events (actor_username, target_username) "
        "WHERE ended_at IS NULL",
        "CREATE INDEX IF NOT EXISTS ix_research_threads_updated_at "
        "ON research_threads (updated_at DESC)",
    )
    for _stmt in _index_migrations:
        try:
            await conn.execute(text(_stmt))
        except Exception as _idx_err:
            logger.warning(
                "init_db: non-critical index migration skipped — %s "
                "(stmt=%s)", _idx_err, _stmt[:80],
            )


async def _migrate_slice_t(conn) -> None:
    """Slice T — index additions + drops (Jun 2026)."""
    from sqlalchemy import text
    _slice_t_indexes = (
        "CREATE INDEX IF NOT EXISTS ix_algo_order_events_order_id_ts "
        "ON algo_order_events (order_id, ts)",
        "CREATE INDEX IF NOT EXISTS ix_admin_email_events_created_at "
        "ON admin_email_events (created_at DESC)",
        "CREATE INDEX IF NOT EXISTS ix_monthly_statements_period "
        "ON monthly_statements (period_year, period_month)",
        "DROP INDEX IF EXISTS ix_strategy_snapshots_date",
        "DROP INDEX IF EXISTS ix_audit_log_path",
    )
    for _stmt in _slice_t_indexes:
        try:
            await conn.execute(text(_stmt))
        except Exception as _t_err:
            logger.warning(
                "init_db: slice-T index migration skipped — %s "
                "(stmt=%s)", _t_err, _stmt[:80],
            )


async def _migrate_s7_trgm_index(conn) -> None:
    """S7 — replace btree audit_log.action index with pg_trgm GIN (graceful)."""
    from sqlalchemy import text
    try:
        await conn.execute(text("DROP INDEX IF EXISTS ix_audit_log_action"))
    except Exception as _trgm_err:
        logger.warning("init_db: could not drop ix_audit_log_action — %s", _trgm_err)
    try:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        await conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_audit_log_action_trgm "
            "ON audit_log USING gin (action gin_trgm_ops)"
        ))
    except Exception as _trgm_err:
        logger.warning(
            "init_db: pg_trgm GIN index for audit_log.action not created "
            "(extension may require superuser) — %s", _trgm_err,
        )


async def _migrate_persistence_tables(conn) -> None:
    """Stage 1-4 OHLCV / instruments / holidays / intraday persistence tables."""
    try:
        from backend.api.persistence.migrations import create_ohlcv_daily_table
        await create_ohlcv_daily_table(conn)
    except Exception as _ohlcv_err:
        logger.warning("init_db: ohlcv_daily migration skipped — %s", _ohlcv_err)
    try:
        from backend.api.persistence.migrations import create_instruments_snapshot_table
        await create_instruments_snapshot_table(conn)
    except Exception as _instr_err:
        logger.warning("init_db: instruments_snapshot migration skipped — %s", _instr_err)
    try:
        from backend.api.persistence.migrations import create_holidays_snapshot_table
        await create_holidays_snapshot_table(conn)
    except Exception as _hol_err:
        logger.warning("init_db: holidays_snapshot migration skipped — %s", _hol_err)
    try:
        from backend.api.persistence.migrations import create_intraday_bars_table
        await create_intraday_bars_table(conn)
    except Exception as _intraday_err:
        logger.warning("init_db: intraday_bars migration skipped — %s", _intraday_err)


async def _migrate_audit_stability_indexes(conn) -> None:
    """Audit a4f91d + a87bc7 — DB stability indexes (Jul 2026)."""
    from sqlalchemy import text
    _audit_indexes = (
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_account_symbol "
        "ON algo_orders (account, symbol)",
        "CREATE INDEX IF NOT EXISTS ix_algo_events_timestamp "
        "ON algo_events (timestamp)",
    )
    for _stmt in _audit_indexes:
        try:
            await conn.execute(text(_stmt))
        except Exception as _ai_err:
            logger.warning(
                "init_db: audit index migration skipped — %s "
                "(stmt=%s)", _ai_err, _stmt[:80],
            )


async def _migrate_code_metrics_perf_snapshots(conn) -> None:
    """code_metrics_snapshots + perf_snapshots index DDLs (idempotent)."""
    from sqlalchemy import text
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_code_metrics_captured_at "
        "ON code_metrics_snapshots (captured_at DESC)"
    ))
    await conn.execute(text(
        "ALTER TABLE code_metrics_snapshots "
        "ADD COLUMN IF NOT EXISTS test_response_times JSONB"
    ))
    for _stmt in (
        "CREATE INDEX IF NOT EXISTS ix_perf_snapshots_page_captured "
        "ON perf_snapshots (page_or_route, captured_at)",
        "CREATE INDEX IF NOT EXISTS ix_perf_snapshots_captured_at "
        "ON perf_snapshots (captured_at DESC)",
    ):
        try:
            await conn.execute(text(_stmt))
        except Exception as _ps_err:
            logger.warning(
                "init_db: perf_snapshots index migration skipped — %s "
                "(stmt=%s)", _ps_err, _stmt[:80],
            )


async def _migrate_daily_book_previous_close(conn) -> None:
    """Add prev_close column to daily_book (idempotent).

    Frozen first-write per (date, account, kind, symbol): captures
    the prior-session settlement LTP at the first snapshot of each
    trading day. COALESCE in the UPSERT ensures subsequent intraday
    writes never overwrite a non-NULL value. Used by _positions_snapshot()
    to supply a correct prev_close during closed-hours reads instead of LTP.

    Originally added the column as `previous_close`; the rename migration
    _migrate_daily_book_rename_prev_close runs after this and renames it.
    This ADD COLUMN is still needed for the very first deploy on a fresh DB.
    """
    from sqlalchemy import text
    # On a post-rename DB, prev_close already exists — the IF NOT EXISTS guard
    # makes this a no-op.  On a fresh DB, create prev_close directly.
    has_prev_close = (await conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name='daily_book' AND column_name='previous_close'"
    ))).fetchone()
    if not has_prev_close:
        await conn.execute(text(
            "ALTER TABLE daily_book "
            "ADD COLUMN IF NOT EXISTS prev_close DOUBLE PRECISION"
        ))


async def _migrate_daily_book_backfill_previous_close(conn) -> None:
    """Backfill prev_close for historical daily_book rows that have NULL.

    Rows written before the prev_close column was added (May–Aug 2026)
    have prev_close = NULL. For each such row, use the most recent prior
    trading day's ltp from the same (account, symbol, kind) as the reference.

    The UPDATE is idempotent: WHERE prev_close IS NULL means already-filled
    rows are never touched. Rows with no prior ltp data remain NULL (first-ever
    snapshot for that symbol — acceptable).
    """
    from sqlalchemy import text
    await conn.execute(text("""
        UPDATE daily_book t
        SET    prev_close = p.ltp
        FROM   daily_book p
        WHERE  t.prev_close IS NULL
          AND  p.ltp IS NOT NULL
          AND  p.account = t.account
          AND  p.symbol  = t.symbol
          AND  p.kind    = t.kind
          AND  p.date    = (
               SELECT MAX(h.date) FROM daily_book h
               WHERE  h.account = t.account
                 AND  h.symbol  = t.symbol
                 AND  h.kind    = t.kind
                 AND  h.date    < t.date
                 AND  h.ltp IS NOT NULL
          )
    """))


async def _migrate_daily_book_previous_close_backup(conn) -> None:
    """Add prev_close_backup column to daily_book (idempotent).

    Saved by fix_daily_book_prev_close before it overwrites prev_close
    with yesterday's ltp. Allows reader safety nets in holdings.py and
    positions_helpers.py to fall back to the original value when the
    rolling-shift UPSERT corrupts prev_close (i.e. sets it equal to ltp).

    Originally added as `previous_close_backup`; the rename migration
    _migrate_daily_book_rename_prev_close renames it after this.
    """
    from sqlalchemy import text
    has_backup = (await conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name='daily_book' AND column_name='previous_close_backup'"
    ))).fetchone()
    if not has_backup:
        await conn.execute(text(
            "ALTER TABLE daily_book "
            "ADD COLUMN IF NOT EXISTS prev_close_backup DOUBLE PRECISION"
        ))


async def _migrate_daily_book_rename_prev_close(conn) -> None:
    """Rename previous_close → prev_close and previous_close_backup → prev_close_backup
    in daily_book (idempotent).

    Only runs when the old column names still exist (pre-rename deploy).
    After rename, subsequent boots see only prev_close / prev_close_backup and
    skip this migration entirely.
    """
    from sqlalchemy import text
    result = await conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name='daily_book' AND column_name='previous_close'"
    ))
    if result.fetchone():
        await conn.execute(text(
            "ALTER TABLE daily_book RENAME COLUMN previous_close TO prev_close"
        ))
        # Only rename backup if it also exists under the old name.
        bk = await conn.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='daily_book' AND column_name='previous_close_backup'"
        ))
        if bk.fetchone():
            await conn.execute(text(
                "ALTER TABLE daily_book RENAME COLUMN previous_close_backup TO prev_close_backup"
            ))


async def _migrate_algo_orders_chase_timing(conn) -> None:
    """Add chase timing + interval columns to algo_orders (idempotent).

    last_attempt_at / next_attempt_at (Unix epoch seconds, DOUBLE
    PRECISION) — written by the chase loop on every cancel-and-replace
    so the chase panel can show a live countdown to the next re-quote.

    interval_seconds (INTEGER) — persisted chase cadence; eliminates
    the need for the UI to re-derive from /admin/settings per-row.

    All three columns are nullable — existing rows keep NULL, which
    the API serialises as None and the frontend treats as "unknown".
    """
    from sqlalchemy import text
    for stmt in (
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS "
        "last_attempt_at DOUBLE PRECISION",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS "
        "next_attempt_at DOUBLE PRECISION",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS "
        "interval_seconds INTEGER",
    ):
        await conn.execute(text(stmt))


async def _migrate_algo_orders_intent(conn) -> None:
    """Add intent column to algo_orders (idempotent).

    intent VARCHAR(16) — NULL for normal open orders; "close" for
    position-close chases so recover_live_chases can reinstate
    intent="close" and bypass the 50-lot Kite ceiling on restart.
    """
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS intent VARCHAR(16)"
    ))


async def _migrate_exchange_schedule_table(conn) -> None:
    """Create the exchange_schedule table and its indexes (idempotent).

    Uses raw DDL so both the unique constraint with NULLS NOT DISTINCT and
    the composite index are created correctly on existing deployments (where
    metadata.create_all would skip already-existing tables). The constraint
    requires PostgreSQL 15+ which is satisfied by our PG17 deployment.
    """
    from sqlalchemy import text as _text
    await conn.execute(_text("""
        CREATE TABLE IF NOT EXISTS exchange_schedule (
            id                  SERIAL PRIMARY KEY,
            gate                VARCHAR(16) NOT NULL,
            exchanges           TEXT[]      NOT NULL,
            date                DATE,
            weekdays            INTEGER[],
            session_name        VARCHAR(32) NOT NULL DEFAULT 'regular',
            is_open             BOOLEAN     NOT NULL DEFAULT TRUE,
            open_time           TIME,
            close_time          TIME,
            snapshot_time       TIME,
            snapshot_reset_time TIME,
            reason              VARCHAR(200),
            source              VARCHAR(16) NOT NULL DEFAULT 'operator'
        )
    """))
    # Idempotent constraint add: DO $$ block avoids aborting the transaction
    # if the constraint already exists (UNIQUE NULLS NOT DISTINCT requires PG15+).
    await conn.execute(_text("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'uq_exchange_schedule_gate_date_session'
            ) THEN
                ALTER TABLE exchange_schedule
                ADD CONSTRAINT uq_exchange_schedule_gate_date_session
                UNIQUE NULLS NOT DISTINCT (gate, date, session_name);
            END IF;
        END $$
    """))
    await conn.execute(_text("""
        CREATE INDEX IF NOT EXISTS ix_exchange_schedule_gate_date
        ON exchange_schedule (gate, date)
    """))


async def _migrate_market_special_sessions_source(conn) -> None:
    """Add `source` column to market_special_sessions (idempotent).

    Distinguishes operator-entered rows (NULL/"manual", e.g. a Diwali
    Muhurat session via /admin) from auto-inserted rows ("nse_auto",
    written by `_task_holiday_refresh` from the NSE feed's per-segment
    `evening_session` field) so the auto-ingestion job's upsert can never
    silently collide with/overwrite an operator-entered row for the same
    (exchange, date, start_time). 2026-10-20 — MCX evening-closed holiday
    granularity fix.
    """
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE market_special_sessions ADD COLUMN IF NOT EXISTS "
        "source VARCHAR(20)"
    ))


async def _migrate_kite_console_pnl_sync_columns(conn) -> None:
    """Add `instrument_type` / `symbol_root` columns + a supporting index
    to `broker_pnl_history` (idempotent, additive — 2026-11-26).

    Function name kept as-is (historical — this migration predates the
    2026-11-28 table rename, which runs BEFORE this function in
    `init_db()`'s ordered list, so by the time this runs the table is
    already named `broker_pnl_history`; its SQL targets were updated to
    match in the same change that added the rename migration).

    The table itself was created very recently (via `_migrate_create_tables`,
    so no separate migration existed for the table itself), and these two
    columns were added to the ORM model in the same change that added
    this function — so on a fresh deploy `create_all` already emits them
    and this is a no-op. It exists anyway, following this file's own
    `_migrate_*` convention exactly, so a database that already created
    the table from an EARLIER version of the model (e.g. a dev box that
    deployed between the table's creation and this column addition)
    still picks the columns up on next startup, same as every other
    additive-column migration in this file.
    """
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE broker_pnl_history ADD COLUMN IF NOT EXISTS "
        "instrument_type VARCHAR(16)"
    ))
    await conn.execute(text(
        "ALTER TABLE broker_pnl_history ADD COLUMN IF NOT EXISTS "
        "symbol_root VARCHAR(64)"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_broker_pnl_history_root "
        "ON broker_pnl_history (account, symbol_root, instrument_type)"
    ))


async def _migrate_kite_console_pnl_sync_broker(conn) -> None:
    """Additive migration — `broker_pnl_history.broker` (2026-11-27,
    Dhan historical trade/ledger backfill). Same `SET LOCAL lock_timeout`
    pattern as every other migration here.

    Function name kept as-is (historical — see
    `_migrate_kite_console_pnl_sync_columns`'s own docstring for why; the
    same reasoning applies here).

    `broker VARCHAR(16) DEFAULT 'kite'` — every row this table has ever
    held before this change came from the Kite Console scraper, so
    backfilling existing rows to `'kite'` is simply correct, not a
    best-effort guess. Postgres applies a column's `DEFAULT` to every
    pre-existing row via catalog metadata (no table rewrite) the instant
    the column is added, so the explicit `UPDATE ... WHERE broker IS
    NULL` below is pure belt-and-suspenders for a column that somehow
    landed nullable with no default applied (e.g. a future manual
    schema edit) — in the normal case it matches zero rows.

    The ORM model's own column is `nullable=False` with
    `server_default="kite"`, matching `_migrate_agents_require_release`'s
    precedent of pairing a NOT-NULL model column with an idempotent
    `ADD COLUMN IF NOT EXISTS ... DEFAULT ...` migration rather than a
    bare nullable column + Python-side default."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE broker_pnl_history ADD COLUMN IF NOT EXISTS "
        "broker VARCHAR(16) DEFAULT 'kite'"
    ))
    await conn.execute(text(
        "UPDATE broker_pnl_history SET broker = 'kite' WHERE broker IS NULL"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_broker_pnl_history_broker "
        "ON broker_pnl_history (broker)"
    ))


async def _migrate_drop_position_pairs_table(conn) -> None:
    """One-time drop of the retired `position_pairs` table.

    The manual position-pin feature (operator-persisted pairs, surfaced via
    `PositionRow.pin_group_key`) was removed per operator decision ("remove
    pair button and manual pair functionality"). This function is the
    idempotent teardown counterpart to the old `_migrate_position_pairs_table`
    it replaces: a deployment that already created the table gets it dropped
    on next startup; a fresh deployment never creates it in the first place
    (the `PositionPair` ORM model and all `/api/positions/pin` routes are
    gone, so `create_all` has nothing left to emit for it either). Safe to
    run forever — `DROP TABLE IF EXISTS` is a no-op once the table is gone.
    """
    from sqlalchemy import text as _text
    await conn.execute(_text("DROP TABLE IF EXISTS position_pairs"))


async def _migrate_drop_order_templates_and_bracket_columns(conn) -> None:
    """One-time drop of the retired `order_templates` table and the 6
    `algo_orders`/`agents` columns that pointed at or mirrored it
    (Bracket/Template-GTT removal, T3.6, 2026-11 — the final sub-sprint
    of a 6-part removal; see T3.1-T3.5's own code for everything that
    stopped reading/writing these first).

    Idempotent teardown counterpart to the retired feature's own schema
    footprint, matching `_migrate_drop_position_pairs_table`'s exact
    precedent: a deployment that still has the table/columns gets them
    dropped on next startup; a fresh deployment never creates any of
    them in the first place (the `OrderTemplate` ORM model and every
    column declaration below are gone from `models.py`, so `create_all`
    has nothing left to emit for them either). Safe to run forever —
    every statement is `IF EXISTS`/`IF NOT EXISTS`, a no-op once already
    applied.

    Order matters, and is NOT arbitrary:
      1. Drop the two REAL foreign-key columns first
         (`algo_orders.template_id`, `agents.legacy_template_id`).
         Dropping a column drops any index/constraint that depends on
         it alone (confirmed live on this Postgres version via a direct
         `pg_constraint` check on prod and dev before writing this
         function) — no separate `DROP CONSTRAINT`/`DROP INDEX` step is
         needed for either FK, its matching index, or `agents`'
         `uq_agents_legacy_template_id` UNIQUE constraint.
      2. Drop the remaining `algo_orders` columns
         (`attached_gtts_json`, `template_overrides_json`,
         `template_hold_override`) and `agents.bracket_config`. None of
         these carry a constraint of their own, but dropping
         `attached_gtts_json` also drops `ix_algo_orders_trail_stop`
         (the old trail-stop partial index predicated on it), the same
         way.
      3. `DROP TABLE IF EXISTS order_templates` LAST, with no CASCADE —
         by this point nothing in the schema should still reference it.
         A live `pg_constraint` check against prod and dev (run before
         writing this function) confirmed the ONLY two constraints with
         `confrelid = order_templates` were the two FKs dropped in step
         1 — so a plain `DROP TABLE` (no CASCADE) is expected to
         succeed outright; if some other, unexpected dependent exists,
         a bare `DROP TABLE` fails loudly instead of silently cascading
         away a dependent this function's own author didn't know about.

    `SET LOCAL lock_timeout` bounds how long each step can wait behind
    any in-flight row lock, matching the Sprint 1a precedent
    (`_migrate_algo_orders_sprint1a_columns`) — a `DROP COLUMN`/
    `DROP TABLE` that collides with a live chase/postback `FOR UPDATE`
    lock fails loudly with a clear `lock_timeout` error instead of
    hanging the whole API startup indefinitely.

    Deliberately NOT touched (confirmed by name, not by accident):
    `algo_orders.hold_json` (generic, shared across every hold
    category — `EXPIRY_CLOSE`/`AGENT_ORDER`/`AGENT_CLOSE`) and
    `algo_orders.superseded_broker_order_ids_json` (chase-owned,
    2026-10-23, unrelated to Bracket). Neither is referenced by this
    function at all.
    """
    from sqlalchemy import text

    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))

    # Step 1 — the two real FK columns. Dropping each also drops its
    # own FK constraint, its own index, and (for legacy_template_id)
    # the uq_agents_legacy_template_id UNIQUE constraint.
    await conn.execute(text(
        "ALTER TABLE algo_orders DROP COLUMN IF EXISTS template_id"
    ))
    await conn.execute(text(
        "ALTER TABLE agents DROP COLUMN IF EXISTS legacy_template_id"
    ))

    # Step 2 — the remaining plain columns.
    for stmt in (
        "ALTER TABLE algo_orders DROP COLUMN IF EXISTS attached_gtts_json",
        "ALTER TABLE algo_orders DROP COLUMN IF EXISTS template_overrides_json",
        "ALTER TABLE algo_orders DROP COLUMN IF EXISTS template_hold_override",
        "ALTER TABLE agents DROP COLUMN IF EXISTS bracket_config",
    ):
        await conn.execute(text(stmt))

    # Step 3 — the table itself, last, no CASCADE.
    await conn.execute(text("DROP TABLE IF EXISTS order_templates"))


async def _migrate_algo_orders_gtt_order_id(conn) -> None:
    """Add gtt_order_id column to algo_orders if not present."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS gtt_order_id VARCHAR(64)"
    ))


async def _migrate_algo_orders_superseded_ids(conn) -> None:
    """Add superseded_broker_order_ids_json column to algo_orders (2026-10-23
    chase robustness). See AlgoOrder.superseded_broker_order_ids_json's own
    docstring in models.py for the full rationale."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS "
        "superseded_broker_order_ids_json TEXT"
    ))


async def _migrate_app_messages_table(conn) -> None:
    """Idempotent — create app_messages table + indexes.

    Uses raw DDL rather than metadata.create_all so the GIN index on
    tags and the partial index on retain_until are both created correctly
    on first boot (SQLAlchemy's create_all does not emit GIN indexes from
    the ORM Index(..., postgresql_using=...) unless the table is brand new;
    this function covers the upgrade path for existing deployments).
    """
    from sqlalchemy import text as _text
    await conn.execute(_text("""
        CREATE TABLE IF NOT EXISTS app_messages (
            id           BIGSERIAL PRIMARY KEY,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            level        VARCHAR(10)  NOT NULL,
            tags         TEXT[]       NOT NULL DEFAULT '{}',
            title        VARCHAR(255),
            body         TEXT         NOT NULL DEFAULT '',
            account      VARCHAR(50),
            symbol       VARCHAR(50),
            data         JSONB,
            retain_until DATE
        )
    """))
    for stmt in [
        "CREATE INDEX IF NOT EXISTS ix_app_messages_created ON app_messages (created_at DESC)",
        "CREATE INDEX IF NOT EXISTS ix_app_messages_tags ON app_messages USING gin(tags)",
        "CREATE INDEX IF NOT EXISTS ix_app_messages_retain ON app_messages (retain_until) WHERE retain_until IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS ix_app_messages_account ON app_messages (account) WHERE account IS NOT NULL",
    ]:
        await conn.execute(_text(stmt))


# `_migrate_order_templates_wing_max_spread_pct` removed (Bracket/
# Template-GTT removal, T3.6, 2026-11) — it added a column to
# `order_templates`, now dropped entirely by
# `_migrate_drop_order_templates_and_bracket_columns` below. Calling
# `ALTER TABLE order_templates ADD COLUMN IF NOT EXISTS ...` against a
# table that no longer exists raises — `IF NOT EXISTS` guards the
# column, not the table — so this had to be removed, not just stop
# being called, or the very next boot after the drop would crash.


async def _migrate_algo_orders_sprint1a_columns(conn) -> None:
    """Sprint 1a — additive nullable columns for the unified order-lifecycle
    data model (docs/proposals/ORDER_LIFECYCLE_DATA_MODEL.md §2.2/§7.1/§7.3).

    Runs INSIDE init_db's normal `engine.begin()` transaction (conn is that
    transaction's connection) — plain `ADD COLUMN IF NOT EXISTS`, nullable,
    no default, no backfill. `SET LOCAL lock_timeout` bounds how long this
    step can wait behind any in-flight transaction already holding a lock
    on algo_orders/algo_order_events (e.g. a live `FOR UPDATE` chase/
    postback row-lock) — on timeout this ALTER (and therefore init_db)
    fails loudly with a clear Postgres `lock_timeout` error instead of
    hanging the whole API startup indefinitely. `SET LOCAL` scopes the
    timeout to this transaction only — it never leaks to any later
    migration step or caller.

    The `oco_pair_id` self-referencing FK is added separately via a
    `pg_constraint`-guarded `DO $$ ... $$` block (`ADD CONSTRAINT` has no
    `IF NOT EXISTS` clause) and marked `NOT VALID` so it never has to scan/
    lock the whole (potentially large) existing `algo_orders` table — a
    future background `VALIDATE CONSTRAINT` pass can upgrade it later.

    Indexes on the new columns are deliberately NOT created here — see
    `_migrate_algo_orders_sprint1a_indexes_concurrent()`, which MUST run
    via a separate AUTOCOMMIT connection OUTSIDE this transaction entirely
    (Postgres hard-errors on `CREATE INDEX CONCURRENTLY` inside a
    transaction block, which would abort this whole transaction — not just
    the index — and crash every migration step still queued behind it in
    `init_db()`).
    """
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    for stmt in (
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS source VARCHAR(32)",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS chase_session_id VARCHAR(36)",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS oco_pair_id INTEGER",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS algo_id VARCHAR(32)",
        "ALTER TABLE algo_order_events ADD COLUMN IF NOT EXISTS "
        "broker_order_id_at_event VARCHAR(32)",
    ):
        await conn.execute(text(stmt))
    await conn.execute(text("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'fk_algo_orders_oco_pair_id'
            ) THEN
                ALTER TABLE algo_orders
                    ADD CONSTRAINT fk_algo_orders_oco_pair_id
                    FOREIGN KEY (oco_pair_id) REFERENCES algo_orders (id)
                    ON DELETE SET NULL
                    NOT VALID;
            END IF;
        END $$;
    """))


async def _migrate_algo_orders_mcp_request_id(conn) -> None:
    """Additive migration — `algo_orders.mcp_request_id` (MCP audit-to-order
    linkage). Mirrors `_migrate_algo_orders_sprint1a_columns`'s exact
    pattern: runs inside init_db's normal `engine.begin()` transaction,
    `SET LOCAL lock_timeout` bounds how long this can wait behind any
    in-flight row lock, plain `ADD COLUMN IF NOT EXISTS` (nullable, no
    default, no backfill) so it's a no-op on an already-migrated DB and
    safe on a fresh one. No index — this column is looked up from the
    mcp_audit side (by request_id), not queried by algo_orders scans."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS "
        "mcp_request_id VARCHAR(32)"
    ))


async def _migrate_agents_cli_source(conn) -> None:
    """Additive migration — `agents.cli_source` (Sprint 1 of the CLI/text
    grammar agent-authoring effort). Mirrors
    `_migrate_algo_orders_mcp_request_id`'s exact pattern: runs inside
    init_db's normal `engine.begin()` transaction, `SET LOCAL lock_timeout`
    bounds how long this can wait behind any in-flight row lock on
    `agents`, plain `ADD COLUMN IF NOT EXISTS` (nullable TEXT, no default,
    no backfill) so it's a no-op on an already-migrated DB and safe on a
    fresh one. No index — this column is provenance/display-only, never
    queried by WHERE clause."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS cli_source TEXT"
    ))


async def _migrate_agents_group_name(conn) -> None:
    """Additive migration — `agents.group_name` (Sprint 7 of the CLI/text
    grammar agent-authoring effort, `#group=...` directive). Mirrors
    `_migrate_agents_cli_source`'s exact pattern: runs inside init_db's
    normal `engine.begin()` transaction, `SET LOCAL lock_timeout` bounds
    how long this can wait behind any in-flight row lock on `agents`,
    plain `ADD COLUMN IF NOT EXISTS` (nullable VARCHAR(64), no default,
    no backfill) so it's a no-op on an already-migrated DB and safe on a
    fresh one. No index — organisational/display metadata only, never
    queried by WHERE clause (unlike `topic`, which drives real
    execution-time tier suppression and must never be confused with
    this column)."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS group_name VARCHAR(64)"
    ))


async def _migrate_agents_given(conn) -> None:
    """Additive migration — `agents.given` (RamboQL Part 2, GIVEN
    server-evaluated bindings). Mirrors `_migrate_agents_cli_source`'s
    exact pattern: runs inside init_db's normal `engine.begin()`
    transaction, `SET LOCAL lock_timeout` bounds how long this can wait
    behind any in-flight row lock on `agents`, plain `ADD COLUMN IF NOT
    EXISTS` (nullable JSONB, no default at the DDL level — the ORM
    column itself defaults to `[]` on insert) so it's a no-op on an
    already-migrated DB and safe on a fresh one. No index — never
    queried by WHERE clause, only read per-row by
    `agent_engine._cycle_evaluate_given_bindings()`."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS given JSONB"
    ))


async def _migrate_agents_preamble(conn) -> None:
    """Additive migration — `agents.preamble` + `agents.preamble_fired_at`
    (grammar-unification plan, Design item 0/2). Mirrors
    `_migrate_agents_given`'s exact pattern: runs inside init_db's normal
    `engine.begin()` transaction, `SET LOCAL lock_timeout` bounds how
    long this can wait behind any in-flight row lock on `agents`, plain
    `ADD COLUMN IF NOT EXISTS` (nullable, no default at the DDL level) so
    it's a no-op on an already-migrated DB and safe on a fresh one. No
    index on either column — `preamble` is never queried by WHERE
    clause, only read per-row by `agent_engine._cycle_run_preamble()`;
    `preamble_fired_at` is only ever compared against a single row's own
    id in the atomic claim UPDATE (`agent_engine._cycle_claim_preamble_
    activation()`), never scanned."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS preamble JSONB"
    ))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS preamble_fired_at TIMESTAMPTZ"
    ))


async def _migrate_agents_preamble_alert_cooldown(conn) -> None:
    """Additive migration — `agents.preamble_alert_last_fired_at`
    (grammar-unification plan, Design item 2 — windowed cooldown gate
    for preamble `alert`/non-debug `log` entries, separate from the
    once-per-activation `preamble_fired_at` column above — see
    `Agent.preamble_alert_last_fired_at`'s own model-column comment for
    why these are two distinct columns rather than one shared field).
    Same pattern as `_migrate_agents_preamble`: `SET LOCAL lock_timeout`,
    plain nullable `ADD COLUMN IF NOT EXISTS`, no index (only ever
    compared against a single row's own id in the windowed claim
    UPDATE, never scanned)."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS preamble_alert_last_fired_at TIMESTAMPTZ"
    ))


async def _migrate_agents_has_explicit_alert(conn) -> None:
    """Additive migration — `agents.has_explicit_alert` (grammar-
    unification plan, Design item 0.C). Unlike every other migration in
    this file, this column is `NOT NULL` with no nullable grace period
    — every pre-existing row must read back `False`, never `NULL`
    (ambiguous tri-state would defeat the whole point of a boolean
    discriminator). `DEFAULT false` is required at the DDL level for
    exactly that reason: a plain `ADD COLUMN ... NOT NULL` with no
    default would fail outright against an already-populated `agents`
    table (Postgres has no value to backfill existing rows with
    otherwise). `SET LOCAL lock_timeout` bounds how long this can wait
    behind any in-flight row lock, same as every other migration here.
    No index — never queried by WHERE clause, only read per-row by
    `agent_engine._ae_dispatch_survivor_entry()`."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS has_explicit_alert "
        "BOOLEAN NOT NULL DEFAULT false"
    ))


async def _migrate_agents_seed_spec_hash(conn) -> None:
    """Additive migration — `agents.seed_spec_hash` (2026-10 fix for
    `seed_action()` silently overwriting an operator's UI edit to a
    seeded `kind='event'` agent on the next `SEED_VERSION` bump — see
    `Agent.seed_spec_hash`'s own model-column comment for the full
    mechanism). Nullable, no default — every pre-existing row reads back
    `NULL`, which `seed_action()` treats as "no seed-write history to
    compare against" (safe to update, identical to today's pre-fix
    behavior for legacy data; only rows seeded AFTER this column exists
    get the new protection). Same pattern as every other migration here:
    `SET LOCAL lock_timeout` bounds how long this can wait behind any
    in-flight row lock, plain `ADD COLUMN IF NOT EXISTS` so it's a no-op
    on an already-migrated DB. No index — only ever compared against a
    single row's own freshly-read `conditions`/`events`/`actions`,
    never scanned by WHERE clause."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS seed_spec_hash VARCHAR(64)"
    ))


async def _migrate_agents_priority(conn) -> None:
    """Additive migration — `agents.priority` (2026-10 routing-tree plan,
    see `Agent.priority`'s own model-column comment for why this is a
    distinct column from `tier`). Same pattern as every other migration
    here: `SET LOCAL lock_timeout` bounds how long this can wait behind
    any in-flight row lock on `agents`, plain `ADD COLUMN IF NOT EXISTS`
    (nullable VARCHAR(16), no default) so it's a no-op on an
    already-migrated DB and safe on a fresh one. No index — only ever
    read per-row by `alert_routing.py`'s resolver, never scanned by
    WHERE clause."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS priority VARCHAR(16)"
    ))


async def _migrate_agents_require_release(conn) -> None:
    """Additive migration — `agents.require_release` + `agents.
    release_timeout_minutes` (Sprint 3, auto-close-short-option plan —
    generic per-agent hold/release infra). Same pattern as every other
    migration here: `SET LOCAL lock_timeout` bounds how long this can
    wait behind any in-flight row lock on `agents`. `require_release`
    is `NOT NULL` with a DDL-level `DEFAULT false` (same reasoning as
    `has_explicit_alert` — a boolean safety switch must never read back
    an ambiguous `NULL`); `release_timeout_minutes` is a plain nullable
    `INTEGER` with no default, matching `priority`'s convention — `None`
    is itself the meaningful "never auto-releases" value. No index on
    either column — both are read per-row only (`_dispatch_live_action`'s
    hold check, the auto-release scan in `background.py`), never
    scanned by a `WHERE` clause."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS require_release "
        "BOOLEAN NOT NULL DEFAULT false"
    ))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS release_timeout_minutes INTEGER"
    ))


async def _migrate_agents_events_operator_edited(conn) -> None:
    """Additive migration — `agents.events_operator_edited` (audit
    finding #8, 2026-11-24). Same `SET LOCAL lock_timeout` pattern as
    every other migration here. `NOT NULL DEFAULT false` for the same
    reason `require_release` has one — every pre-existing row reads
    back `False` (additive-sync keeps running for it, unchanged
    behaviour), never an ambiguous `NULL`."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS events_operator_edited "
        "BOOLEAN NOT NULL DEFAULT false"
    ))


async def _migrate_agents_strip_notify_from_actions(conn) -> None:
    """One-time data normalization — strips the retired `notify` sibling
    key from every entry of every `agents.actions` AND `agents.preamble`
    JSONB array (2026-11 channel-authoring retirement: the
    `notify=[...]` action-call param is removed with no replacement;
    see `actions.py`'s former "Part B" block and
    `routes/agents.py:_age_validate_action_entries`'s rejection of a
    `notify` key on any future save).

    2026-11-08 audit fix (item 9) — the original version of this
    migration only covered `actions`. `preamble` (a saved cycle-agent's
    unconditional-or-cooldown-gated statement list, see the
    "Saved cycle-agent preamble" design entry) carries the SAME shared
    statement vocabulary a DO-clause action does, so a hand-authored or
    API/MCP-written `notify=[...]` call could just as easily have landed
    there. The original fix's own live DB check (confirmed zero `actions`
    rows affected) was not re-run against `preamble` specifically for
    this follow-up — this closes the gap structurally for the future,
    not a claim that live `preamble` data was re-verified clean.

    Pure SQL, not a Python row-by-row rewrite — unlike a hypothetical
    sibling migration that also touched `conditions`/`events`/`actions`
    content covered by `event_agents.compute_seed_spec_hash()`, `notify`
    was NEVER part of any seeded agent's own actions (no `SEEDED_AGENTS`
    spec in `event_agents.py`, nor any `BUILTIN_AGENTS` spec in
    `agent_engine.py`, ever declares one — confirmed by grep before
    writing this migration) — `notify` only ever appeared on an
    operator-authored cycle agent's own DO-clause action. Stripping it
    therefore can never touch a seeded row's `seed_spec_hash` baseline
    (the hash covers `conditions`/`events`/`actions`), so no companion
    hash-recompute step is needed here, unlike a migration that touched
    seeded content.

    Idempotent: the `WHERE EXISTS (...)` guard only matches a row that
    actually still has a `notify` key on some object element of
    `actions`/`preamble`, so a re-run (next boot) is a no-op UPDATE of
    zero rows. `jsonb_typeof(elem) = 'object'` guards the
    `elem - 'notify'` subtraction — entries are always objects by
    construction (`_age_validate_action_entries` requires `{"type":
    ..., "params": {...}}`), but the CASE keeps a malformed non-object
    element (if one ever existed) untouched rather than raising.
    `actions`/`preamble` are both ORDERED lists (an agent's own
    execution order), so the rebuild uses `WITH ORDINALITY` +
    `jsonb_agg(... ORDER BY ord)` to make that order explicit and
    guaranteed, rather than relying on `jsonb_array_elements()`'s own
    (today incidentally stable, but unspecified) iteration order.
    `SET LOCAL lock_timeout` bounds how long this can wait behind any
    in-flight row lock on `agents`, same pattern as every other
    migration here. The two columns are stripped via two independent
    `UPDATE` statements rather than one combined query, since a row can
    have either column `NULL` independently of the other (`preamble`
    is optional; a non-persistent/dry-run agent may carry no `preamble`
    at all) — a single combined `WHERE` would need to handle every
    `(actions NULL/preamble NULL)` combination, more complex for no
    benefit over two simple, independently idempotent statements.
    """
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text("""
        UPDATE agents
        SET    actions = (
            SELECT COALESCE(
                jsonb_agg(
                    CASE WHEN jsonb_typeof(elem) = 'object'
                         THEN elem - 'notify'
                         ELSE elem
                    END
                    ORDER BY ord
                ),
                '[]'::jsonb
            )
            FROM jsonb_array_elements(actions) WITH ORDINALITY AS t(elem, ord)
        )
        WHERE  actions IS NOT NULL
          AND  jsonb_typeof(actions) = 'array'
          AND  EXISTS (
                SELECT 1 FROM jsonb_array_elements(actions) AS e
                WHERE jsonb_typeof(e) = 'object' AND e ? 'notify'
          )
    """))
    await conn.execute(text("""
        UPDATE agents
        SET    preamble = (
            SELECT COALESCE(
                jsonb_agg(
                    CASE WHEN jsonb_typeof(elem) = 'object'
                         THEN elem - 'notify'
                         ELSE elem
                    END
                    ORDER BY ord
                ),
                '[]'::jsonb
            )
            FROM jsonb_array_elements(preamble) WITH ORDINALITY AS t(elem, ord)
        )
        WHERE  preamble IS NOT NULL
          AND  jsonb_typeof(preamble) = 'array'
          AND  EXISTS (
                SELECT 1 FROM jsonb_array_elements(preamble) AS e
                WHERE jsonb_typeof(e) = 'object' AND e ? 'notify'
          )
    """))


# `_migrate_agents_bracket_columns` removed (Bracket/Template-GTT
# removal, T3.6, 2026-11) — it added `agents.legacy_template_id` +
# `agents.bracket_config`, both dropped by
# `_migrate_drop_order_templates_and_bracket_columns` below, plus a FK
# constraint referencing `order_templates(id)`, a table also dropped
# there. Leaving this function in place would have silently RE-ADDED
# both columns on every future boot (its `ADD COLUMN IF NOT EXISTS`
# only guards against re-adding an already-present column, not against
# recreating a column this project has deliberately removed), and its
# FK-ADD statement would raise outright once `order_templates` is gone.
#
# `_migrate_order_templates_group_and_tags` removed (Bracket/
# Template-GTT removal, T3.6, 2026-11) — it added columns to
# `order_templates`, which no longer exists. Same "ALTER TABLE ...
# ADD COLUMN IF NOT EXISTS raises against a dropped table" hazard as
# `_migrate_order_templates_wing_max_spread_pct` above.


# Sprint 1a — CREATE INDEX CONCURRENTLY statements for the three new
# algo_orders columns. Index names deliberately match the names
# SQLAlchemy's default `index=True` naming convention produces
# (`ix_<table>_<column>`) for the equivalent mapped_column declarations in
# models.py, so a brand-new DB's `create_all()` (which DOES build these
# indexes transactionally, since the table has zero rows at creation time)
# and this idempotent CONCURRENTLY statement never race to create two
# differently-named indexes for the same column.
_SPRINT1A_CONCURRENT_INDEX_STATEMENTS: tuple[str, ...] = (
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_algo_orders_source "
    "ON algo_orders (source)",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_algo_orders_chase_session_id "
    "ON algo_orders (chase_session_id)",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_algo_orders_oco_pair_id "
    "ON algo_orders (oco_pair_id)",
)


async def _migrate_algo_orders_sprint1a_indexes_concurrent() -> None:
    """Create the Sprint 1a indexes via `CREATE INDEX CONCURRENTLY`.

    MUST be called AFTER init_db's `engine.begin()` block has exited (so
    the columns from `_migrate_algo_orders_sprint1a_columns` already exist)
    and MUST NOT be called with that block's `conn` — `CREATE INDEX
    CONCURRENTLY` cannot run inside any transaction at all. Each statement
    runs on its own connection opened via `engine.connect()` with
    `isolation_level="AUTOCOMMIT"` (no implicit transaction is ever opened
    on it), and is wrapped in its own try/except: a single index failure
    (e.g. a stale `INVALID` index left by a previously-interrupted
    CONCURRENTLY build, or a lock-wait timeout) logs and continues rather
    than raising — `init_db()` must never fail to boot the whole API over
    a non-critical index.
    """
    from sqlalchemy import text
    for stmt in _SPRINT1A_CONCURRENT_INDEX_STATEMENTS:
        try:
            async with engine.connect() as conn:
                await conn.execution_options(isolation_level="AUTOCOMMIT")
                await conn.execute(text(stmt))
        except Exception as e:
            logger.error(
                f"Database: Sprint 1a CONCURRENTLY index step failed "
                f"({stmt[:70]}...): {e}"
            )


async def init_db() -> None:
    """Create all tables (idempotent).

    `broker_accounts` is intentionally EXCLUDED from create_all on the
    branch-local engine — the table lives in the shared `ramboq` DB
    (see `_shared_engine`) and reads/writes route there via
    `shared_async_session`. Excluding it from the branch-local schema
    prevents re-provisioning dev from recreating an orphan empty table
    that no code touches. The table itself is created on `_shared_engine`
    in a separate call below.
    """
    async with engine.begin() as conn:
        # MUST run BEFORE `_migrate_create_tables()` — see this
        # function's own docstring for why (create_all would otherwise
        # create a brand-new empty `broker_pnl_history` table while the
        # real historical data sits orphaned under the old name).
        await _migrate_rename_kite_console_pnl_sync_to_broker_pnl_history(conn)
        await _migrate_create_tables(conn)
        await _migrate_algo_orders_base(conn)
        await _migrate_agent_events_rename(conn)
        await _migrate_agents_columns(conn)
        await _migrate_users_columns(conn)
        await _migrate_audit_and_request(conn)
        await _migrate_slice_g(conn)
        await _migrate_slice_l(conn)
        await _migrate_slice_m(conn)
        await _migrate_watchlist_global(conn)
        await _migrate_order_hold(conn)
        await _migrate_log_events(conn)
        await _migrate_grammar_source_and_schema_version(conn)
        await _migrate_slice_q(conn)
        await _migrate_slice_s6_watchlist_fk(conn)
        await _migrate_slice_r6_indexes(conn)
        await _migrate_slice_t(conn)
        await _migrate_s7_trgm_index(conn)
        await _migrate_persistence_tables(conn)
        await _migrate_audit_stability_indexes(conn)
        await _migrate_code_metrics_perf_snapshots(conn)
        await _migrate_daily_book_previous_close(conn)
        await _migrate_daily_book_previous_close_backup(conn)
        await _migrate_daily_book_rename_prev_close(conn)
        await _migrate_daily_book_backfill_previous_close(conn)
        await _migrate_algo_orders_chase_timing(conn)
        await _migrate_algo_orders_intent(conn)
        await _migrate_algo_orders_gtt_order_id(conn)
        await _migrate_algo_orders_superseded_ids(conn)
        await _migrate_exchange_schedule_table(conn)
        await _migrate_app_messages_table(conn)
        await _migrate_algo_orders_sprint1a_columns(conn)
        await _migrate_algo_orders_mcp_request_id(conn)
        await _migrate_agents_cli_source(conn)
        await _migrate_agents_group_name(conn)
        await _migrate_agents_given(conn)
        await _migrate_agents_preamble(conn)
        await _migrate_agents_preamble_alert_cooldown(conn)
        await _migrate_agents_has_explicit_alert(conn)
        await _migrate_agents_seed_spec_hash(conn)
        await _migrate_agents_priority(conn)
        await _migrate_agents_require_release(conn)
        await _migrate_agents_events_operator_edited(conn)
        await _migrate_agents_strip_notify_from_actions(conn)
        await _migrate_drop_position_pairs_table(conn)
        await _migrate_market_special_sessions_source(conn)
        await _migrate_kite_console_pnl_sync_columns(conn)
        await _migrate_kite_console_pnl_sync_broker(conn)
        # MUST run LAST in this transaction — drops order_templates and
        # the 6 AlgoOrder/Agent columns that pointed at it. See the
        # function's own docstring for the full rationale and ordering.
        await _migrate_drop_order_templates_and_bracket_columns(conn)
    logger.info("Database: tables verified")

    # Sprint 1a — CONCURRENTLY index creation. MUST run after the
    # `engine.begin()` block above has exited (columns must already exist,
    # and CONCURRENTLY itself cannot run inside any transaction). Never
    # raises — see the function's own docstring.
    await _migrate_algo_orders_sprint1a_indexes_concurrent()

    # broker_accounts schema lives on the SHARED engine (ramboq DB) — always
    # points at prod's broker_accounts regardless of deploy_branch. Run
    # create_table + idempotent ALTERs here so both dev and prod agree on
    # the schema; on prod this is a no-op (columns already exist), on dev
    # it never touches the branch-local DB (which no longer has the table).
    await _ensure_shared_broker_schema()

    # Seed grammar tokens (condition / notify / action catalog) BEFORE agents
    # so any agent referencing a token can validate against the catalog.
    from backend.api.algo.grammar import seed_grammar_tokens
    await seed_grammar_tokens()

    # Load the grammar dispatch table — resolves every is_active token's
    # resolver path into an importable callable. Called again whenever the
    # admin edits a token (future UI endpoint).
    from backend.api.algo.grammar_registry import REGISTRY
    await REGISTRY.reload()

    # Seed agent templates (reusable notify/condition sub-trees). Has
    # to land BEFORE seed_agents so any builtin agent referencing a
    # template via $ref can resolve it on first dispatch.
    from backend.api.algo.template_registry import seed_agent_templates
    await seed_agent_templates()

    # Seed built-in agents
    from backend.api.algo.agent_engine import seed_agents
    await seed_agents()

    # Part 3 (Phase A) of the order/place_order unification (2026-10) —
    # one-time, idempotent backfill rewriting every stored `Agent.actions`
    # JSON entry's `"type": "place_order"` to `"type": "order"`. Runs
    # AFTER seed_agents() so any row freshly inserted/re-synced this boot
    # is covered by the same scan. Safe to call on every boot — a second
    # run finds nothing left to rewrite.
    from backend.api.algo.agent_engine import migrate_order_action_type_rename
    await migrate_order_action_type_rename()

    # Sprint D2 (Agent/Bracket/Template unification phase) — one-time,
    # self-contained backfill-then-DROP of the legacy agent_fragments
    # table. Runs AFTER seed_agents() so the migration's own slug-
    # collision check sees every built-in cycle/event agent's slug
    # already in place, and AFTER seed_agent_templates() above (which now
    # writes system Agent(kind='template') rows directly) so a system
    # Template's slug is already occupied before this reads the old
    # table's rows. No-ops immediately once the table is gone.
    from backend.api.algo.template_registry import migrate_and_retire_agent_fragments
    await migrate_and_retire_agent_fragments()

    # Rebuild the $ref cache in case this boot just backfilled new rows.
    from backend.api.algo.template_registry import REGISTRY as _tmpl_registry_boot
    await _tmpl_registry_boot.reload()

    # Seed DB-backed settings (populates `settings` table from
    # backend/shared/helpers/settings.py seed list; preserves operator
    # overrides on subsequent boots).
    from backend.shared.helpers.settings import seed_settings
    await seed_settings()

    # `templates_seed.seed_templates()` (system OrderTemplate rows —
    # Default Bull / Default Bear / Default Short Vol / None) and Sprint
    # E's OrderTemplate -> Agent(kind='bracket') mirror sync
    # (`bracket_registry.migrate_order_templates_to_bracket_agents()`)
    # are both removed (Bracket/Template-GTT removal, T3.1/T3.6, 2026-11)
    # along with `templates_seed.py` and `bracket_registry.py` themselves.
    # The `order_templates` table itself (and the AlgoOrder/Agent columns
    # that pointed at it) is dropped in the same T3.6 sub-sprint, via a
    # dedicated idempotent migration inside this file's own
    # `engine.begin()` block above. Any pre-existing `kind='bracket'`
    # Agent row is left in place (it is not deleted by this removal) but
    # is no longer kept in sync with anything, since there is nothing
    # left to sync from.

    # Seed the single shared 'Pinned' watchlist + migrate any per-user
    # Pinned/Default rows into it. Idempotent.
    from backend.api.routes.watchlist import seed_global_pinned
    await seed_global_pinned()

    # Seed illustrative special-session rows (idempotent — skips if already
    # present). Operator replaces/adds rows via DB when the exchange
    # publishes its actual Muhurat schedule.
    await seed_special_sessions()

    # Pre-warm the in-process special-sessions cache (2026-10-20 fix) —
    # we're on the main loop right here, so this is a direct `await`
    # with no `run_on_main_loop` hop. Without this, the first sync
    # caller of `fetch_special_sessions()` from an async context already
    # running on the main loop (ticket placement, basket, template
    # attach, chase) would hit the self-deadlock guard and the cache
    # would start the day poisoned to "no special session." See
    # `backend/brokers/broker_apis.py:fetch_special_sessions` docstring.
    from backend.brokers.broker_apis import warm_special_sessions_cache
    await warm_special_sessions_cache()

    # Warm the alert-recipient cache from the users table so the very
    # first alert after a restart already routes to the right addresses.
    from backend.shared.helpers.alert_utils import refresh_alert_recipients
    await refresh_alert_recipients()

    # Warm the manual-sentinel agent id cache (2026-10 audit fix) — lets
    # `resolve_origin()` (a sync, no-I/O function used deep inside the
    # alert renderer hot-path) recognise the "manual" sentinel Agent row
    # by id alone, for callers that only have a bare `agent_id` with no
    # resolved name (e.g. order-failure alerts).
    from backend.shared.helpers.alert_utils import warm_manual_agent_id_cache
    await warm_manual_agent_id_cache()


async def seed_special_sessions() -> None:
    """Insert illustrative special-session rows at boot (idempotent).

    These are example rows that demonstrate the override mechanism.  The
    operator should replace / extend them before the relevant dates arrive
    (NSE/MCX publish Muhurat timings ~2 weeks in advance).

    Primary key is ``(exchange, date, start_time)`` so the SELECT-before-
    INSERT guard is exact and concurrent boots cannot duplicate rows.

    2026-11-01 correction: the values below were originally seeded in
    July 2026 as a placeholder guess (date=2026-11-01, 18:00-19:00),
    months before NSE/MCX actually published their real 2026 Muhurat
    circulars. Those real circulars (both issued 2026-10-19 —
    NSE/CMTR/76941, NSE/FAOP/76940, and MCX/TRD/590/2026) say the real
    session is on Sunday 2026-11-08, not 2026-11-01, and runs ~14:20-
    15:40 (NSE: continuous trading opens 14:20, F&O normal market to
    15:40, CM closing auction ends 15:15) / ~14:20-15:30 (MCX, per a
    secondary source citing the same circular — not independently
    verified against the primary MCX PDF). The wrong placeholder was
    live in prod for ~4 months and fired a real (confusing but
    code-correct) "market open" alert on the wrong Sunday before this
    was caught and fixed. Confirmed via live restart test that this
    function has NO live NSE/MCX fetch of any kind — it is pure
    hardcoded Python, re-inserted byte-for-byte on every boot if the
    row is missing. Correcting this value does NOT retroactively fix
    an already-seeded wrong row in an existing database — that needs a
    one-time manual DELETE (already done on prod 2026-11-01) before the
    corrected row can seed in.
    """
    from datetime import date as _date, time as _time
    from sqlalchemy import select
    from backend.api.models import MarketSpecialSession

    _SEED_ROWS: list[dict] = [
        # NSE Diwali Muhurat 2026 — operator updates annually.
        {
            "exchange":   "NSE",
            "date":       _date(2026, 11, 8),
            "start_time": _time(14, 20),
            "end_time":   _time(15, 40),
            "reason":     "Diwali Muhurat 2026",
        },
        # MCX Diwali Muhurat 2026 — same date, slightly different close.
        {
            "exchange":   "MCX",
            "date":       _date(2026, 11, 8),
            "start_time": _time(14, 20),
            "end_time":   _time(15, 30),
            "reason":     "Diwali Muhurat 2026 (MCX)",
        },
    ]

    async with async_session() as session:
        for row in _SEED_ROWS:
            exists_q = await session.execute(
                select(MarketSpecialSession).where(
                    MarketSpecialSession.exchange   == row["exchange"],
                    MarketSpecialSession.date       == row["date"],
                    MarketSpecialSession.start_time == row["start_time"],
                )
            )
            if exists_q.first() is None:
                session.add(MarketSpecialSession(**row))
        await session.commit()
    logger.info("seed_special_sessions: seed check complete")


def _display_order_for_account(acct: str, broker_id: str, kite_n: int, groww_n: int) -> int:
    """Return the canonical display_order for an account."""
    bid = (broker_id or "").lower()
    if acct == "DH6847":
        return 999
    if acct == "DH3747":
        return 100
    if "kite" in bid or "zerodha" in bid:
        return kite_n * 10
    if "groww" in bid:
        return 200 + (groww_n - 1) * 10
    return 500


async def _seed_circuit_breaker_for_dh6847() -> None:
    """One-shot migration: set circuit_breaker_enabled=TRUE for DH6847."""
    from sqlalchemy import text
    async with _shared_engine.begin() as conn:
        already_enabled = await conn.scalar(
            text(
                "SELECT circuit_breaker_enabled FROM broker_accounts "
                "WHERE account = 'DH6847' LIMIT 1"
            )
        )
        if already_enabled is False:
            await conn.execute(
                text(
                    "UPDATE broker_accounts "
                    "SET circuit_breaker_enabled = TRUE "
                    "WHERE account = 'DH6847'"
                )
            )
            logger.info(
                "_ensure_shared_broker_schema: circuit_breaker_enabled seeded for DH6847"
            )


def _build_display_order_map(rows: list) -> list[tuple[str, int]]:
    """Build (account, display_order) pairs for a list of (account, broker_id) rows."""
    kite_n = groww_n = 0
    order_map: list[tuple[str, int]] = []
    for acct, broker_id in rows:
        bid = (broker_id or "").lower()
        if "kite" in bid or "zerodha" in bid:
            kite_n += 1
        elif "groww" in bid:
            groww_n += 1
        order = _display_order_for_account(acct, broker_id, kite_n, groww_n)
        order_map.append((acct, order))
    return order_map


async def _seed_display_order() -> None:
    """One-shot migration: assign canonical display_order to all broker accounts."""
    from sqlalchemy import text
    async with _shared_engine.begin() as conn:
        do_already = await conn.scalar(
            text("SELECT 1 FROM broker_accounts WHERE display_order != 500 LIMIT 1")
        )
        if do_already:
            return
        rows = (await conn.execute(
            text("SELECT account, broker_id FROM broker_accounts ORDER BY account")
        )).fetchall()
        order_map = _build_display_order_map(rows)
        if order_map:
            cases = " ".join(f"WHEN :a{i} THEN :o{i}" for i in range(len(order_map)))
            params: dict = {}
            for i, (a, o) in enumerate(order_map):
                params[f"a{i}"] = a
                params[f"o{i}"] = o
            params["accounts"] = tuple(a for a, _ in order_map)
            await conn.execute(
                text(
                    f"UPDATE broker_accounts "
                    f"SET display_order = CASE account {cases} END "
                    f"WHERE account IN :accounts"
                ),
                params,
            )
        logger.info(
            "_ensure_shared_broker_schema: display_order seeded for %d accounts",
            len(rows),
        )


async def _ensure_shared_broker_schema() -> None:
    """Create + migrate broker_accounts on the shared engine (ramboq DB).

    Runs after `init_db()`'s branch-local block. On prod (which already
    has broker_accounts + all columns) every statement is a no-op via
    IF NOT EXISTS. On dev the branch-local DB doesn't have the table
    at all (dropped Jul 2026); this block writes only to the shared
    ramboq DB.

    Idempotent — safe to run on every boot.
    """
    from sqlalchemy import text
    from backend.api.models import BrokerAccount  # noqa: F401
    async with _shared_engine.begin() as conn:
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(
                sync_conn,
                tables=[BrokerAccount.__table__],
                checkfirst=True,
            )
        )
        for stmt in (
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS client_id VARCHAR(64)",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS access_token_enc TEXT",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS priority INTEGER "
            "NOT NULL DEFAULT 100",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS extra_config JSONB "
            "NOT NULL DEFAULT '{}'::jsonb",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
            "historical_data_enabled BOOLEAN NOT NULL DEFAULT TRUE",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
            "poll_priority VARCHAR(8) NOT NULL DEFAULT 'hot'",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
            "auto_downgrade_enabled BOOLEAN NOT NULL DEFAULT FALSE",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
            "auto_downgraded_at TIMESTAMPTZ",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
            "auto_downgrade_reason TEXT",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
            "circuit_breaker_enabled BOOLEAN NOT NULL DEFAULT FALSE",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
            "display_order INTEGER NOT NULL DEFAULT 500",
        ):
            await conn.execute(text(stmt))

    # broker_connection_events lives in the shared DB (ramboq) — same as broker_accounts
    try:
        from backend.api.persistence.migrations import create_broker_connection_events_table
        async with _shared_engine.begin() as _bce_conn:
            await create_broker_connection_events_table(_bce_conn)
    except Exception as _bce_err:
        logger.warning("shared schema: broker_connection_events migration skipped — %s", _bce_err)

    # broker_issue_daily — nightly rollup of broker_connection_events
    try:
        from backend.api.persistence.migrations import create_broker_issue_daily_table
        async with _shared_engine.begin() as _bid_conn:
            await create_broker_issue_daily_table(_bid_conn)
    except Exception as _bid_err:
        logger.warning("shared schema: broker_issue_daily migration skipped — %s", _bid_err)

    await _seed_circuit_breaker_for_dh6847()
    await _seed_display_order()
    logger.info("Shared broker schema verified on ramboq")


async def get_session() -> AsyncSession:
    """Yield an async session (for use in route handlers)."""
    async with async_session() as session:
        yield session
