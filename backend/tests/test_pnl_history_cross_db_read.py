"""Tests for the dev→prod read-only cross-database session mechanism for
`broker_pnl_history` (2026-11-29, operator-requested).

Mechanism under test lives in `backend/api/database.py`:
  - `_pnl_history_cross_db_enabled()` — the three gates (hardcoded prod
    exclusion, explicit dev opt-in via `cap_in_dev.pnl_history_read_from_prod`,
    read-only credentials present and distinct from `db_user`).
  - `resolve_pnl_history_session_factory()` — the one accessor every
    `BrokerPnlHistory` reader (`pnl_history.py`, `routes/history.py`) uses.
  - `_pnl_ro_self_check()` — the empirical `has_table_privilege()` guard.
  - `PnlHistorySourceUnavailable` — the exception every caller must map
    to an explicit "unavailable" response, never a silent empty fallback.

What CANNOT be exercised here, and why: there is no real second
PostgreSQL role or a real `ramboq` database reachable from a sandboxed
test run. Every case below uses a fake async-context-manager session
factory (the same `_FakeSessionCtx` convention this test suite already
uses for `async_session` — see `test_kite_console_pnl_sync.py`) in place
of a real asyncpg connection. The live cross-database connection itself
(the actual `CREATE ROLE` + `GRANT SELECT` + real network round-trip to
prod's `ramboq` database) must be verified once against the real dev
server after deployment — this is the same verification gap the
`test_migrate_rename_broker_pnl_history.py` module docstring already
flags for a different Postgres-only mechanism in this same file.

Every test resets the three module-level caches
(`_PNL_CROSS_DB_ENABLED`, `_pnl_ro_sessionmaker`/`_pnl_ro_engine`,
`_pnl_ro_self_check_done`) before and after, since they are memoised
per-process by design (see `_pnl_history_cross_db_enabled()`'s own
docstring) and would otherwise leak state between test cases.
"""

from __future__ import annotations

import pytest

from backend.api import database as db


@pytest.fixture(autouse=True)
def _reset_pnl_ro_module_state(monkeypatch):
    """Resets every module-level cache this mechanism memoises, before
    and after each test, so no test's config/secrets stub leaks into
    the next one."""
    monkeypatch.setattr(db, "_PNL_CROSS_DB_ENABLED", None)
    monkeypatch.setattr(db, "_pnl_ro_engine", None)
    monkeypatch.setattr(db, "_pnl_ro_sessionmaker", None)
    monkeypatch.setattr(db, "_pnl_ro_self_check_done", False)
    yield
    monkeypatch.setattr(db, "_PNL_CROSS_DB_ENABLED", None)
    monkeypatch.setattr(db, "_pnl_ro_engine", None)
    monkeypatch.setattr(db, "_pnl_ro_sessionmaker", None)
    monkeypatch.setattr(db, "_pnl_ro_self_check_done", False)


def _stub_config(monkeypatch, *, deploy_branch: str, cap_in_dev: dict | None = None):
    cfg = {"deploy_branch": deploy_branch}
    if cap_in_dev is not None:
        cfg["cap_in_dev"] = cap_in_dev
    monkeypatch.setattr(db, "config", cfg)


def _stub_secrets(monkeypatch, values: dict):
    monkeypatch.setattr(db, "secrets", values)


class _FakeSessionCtx:
    """Minimal async-context-manager stand-in for a sessionmaker's
    `async with factory() as session:` usage — mirrors the convention
    already used throughout `test_kite_console_pnl_sync.py`.

    `scalar_value` is the single-value legacy shape (every `execute()`
    call returns the same scalar) — kept for the existing
    self-check-finds-write-privilege / self-check-passes tests, which
    only ever issue one execute() before this class existed to issue
    two (SELECT-check, then write-check). `scalar_values`, when given,
    is consumed one value per `execute()` call, in order (repeating the
    last value once exhausted) — needed once `_pnl_ro_self_check()`
    itself issues two sequential queries. `raise_on_call_index` raises
    `raise_on_execute` only on that one (0-based) call, so a test can
    simulate "the self-check passes, then a LATER query fails" —
    the realistic query-time-failure shape, not merely an engine-build
    failure."""

    def __init__(
        self, scalar_value=None, raise_on_execute: "Exception | None" = None,
        scalar_values: "list | None" = None, raise_on_call_index: "int | None" = None,
    ):
        self._scalar_value = scalar_value
        self._scalar_values = scalar_values
        self._raise_on_execute = raise_on_execute
        self._raise_on_call_index = raise_on_call_index
        self.executed = []

    def __call__(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, stmt):
        call_index = len(self.executed)
        self.executed.append(stmt)
        if (
            self._raise_on_call_index is not None
            and call_index == self._raise_on_call_index
        ):
            raise self._raise_on_execute
        if self._raise_on_execute is not None and self._raise_on_call_index is None:
            raise self._raise_on_execute

        class _Result:
            def __init__(self, value):
                self._value = value

            def scalar(self):
                return self._value

        if self._scalar_values is not None:
            idx = min(call_index, len(self._scalar_values) - 1)
            return _Result(self._scalar_values[idx])
        return _Result(self._scalar_value)


class TestPnlHistoryCrossDbEnabled:
    """`_pnl_history_cross_db_enabled()` — the three gates, each
    independently required."""

    def test_main_branch_is_hardcoded_false_regardless_of_flag(self, monkeypatch):
        """The hardcoded structural exclusion — prod never activates
        this, even if `cap_in_dev` (wrongly) carries the flag true on a
        misconfigured server."""
        _stub_config(
            monkeypatch, deploy_branch="main",
            cap_in_dev={"pnl_history_read_from_prod": True},
        )
        _stub_secrets(monkeypatch, {
            "pnl_history_ro_db_user": "ramboq_pnl_ro",
            "pnl_history_ro_db_password": "x",
            "db_user": "rambo_admin",
        })
        assert db._pnl_history_cross_db_enabled() is False

    def test_dev_branch_no_flag_is_false(self, monkeypatch):
        _stub_config(monkeypatch, deploy_branch="dev", cap_in_dev={})
        _stub_secrets(monkeypatch, {
            "pnl_history_ro_db_user": "ramboq_pnl_ro",
            "pnl_history_ro_db_password": "x",
            "db_user": "rambo_admin",
        })
        assert db._pnl_history_cross_db_enabled() is False

    def test_dev_branch_flag_true_no_credentials_is_false(self, monkeypatch):
        _stub_config(
            monkeypatch, deploy_branch="dev",
            cap_in_dev={"pnl_history_read_from_prod": True},
        )
        _stub_secrets(monkeypatch, {"db_user": "rambo_admin"})
        assert db._pnl_history_cross_db_enabled() is False

    def test_dev_branch_flag_true_ro_user_equals_db_user_is_false(self, monkeypatch):
        """A pasted-in `rambo_admin` credential in the read-only slot
        must be refused outright — it would defeat the read-only
        guarantee (constraint 1)."""
        _stub_config(
            monkeypatch, deploy_branch="dev",
            cap_in_dev={"pnl_history_read_from_prod": True},
        )
        _stub_secrets(monkeypatch, {
            "pnl_history_ro_db_user": "rambo_admin",
            "pnl_history_ro_db_password": "x",
            "db_user": "rambo_admin",
        })
        assert db._pnl_history_cross_db_enabled() is False

    def test_dev_branch_flag_true_distinct_credentials_is_true(self, monkeypatch):
        _stub_config(
            monkeypatch, deploy_branch="dev",
            cap_in_dev={"pnl_history_read_from_prod": True},
        )
        _stub_secrets(monkeypatch, {
            "pnl_history_ro_db_user": "ramboq_pnl_ro",
            "pnl_history_ro_db_password": "x",
            "db_user": "rambo_admin",
        })
        assert db._pnl_history_cross_db_enabled() is True

    def test_memoised_after_first_call(self, monkeypatch):
        """Once computed, the result is cached — a later config change
        within the same process does not flip the answer (matches the
        documented 'checked once at startup' intent)."""
        _stub_config(monkeypatch, deploy_branch="dev", cap_in_dev={})
        _stub_secrets(monkeypatch, {"db_user": "rambo_admin"})
        assert db._pnl_history_cross_db_enabled() is False

        # Flip the underlying config after the first call — the cached
        # answer must not change.
        _stub_config(
            monkeypatch, deploy_branch="dev",
            cap_in_dev={"pnl_history_read_from_prod": True},
        )
        _stub_secrets(monkeypatch, {
            "pnl_history_ro_db_user": "ramboq_pnl_ro",
            "pnl_history_ro_db_password": "x",
            "db_user": "rambo_admin",
        })
        assert db._pnl_history_cross_db_enabled() is False


class TestResolvePnlHistorySessionFactory:
    """`resolve_pnl_history_session_factory()` — the one accessor every
    `BrokerPnlHistory` reader uses."""

    @pytest.mark.asyncio
    async def test_disabled_returns_none(self, monkeypatch):
        """When the gate is off, the function returns `None` — NOT
        `database.async_session` directly. See the function's own
        docstring: `pnl_history.py` and `routes/history.py` each need
        to fall back to their OWN appropriate local `async_session`
        reference (one re-imports fresh per call, the other is bound
        once at module scope and patched by name in tests), so the
        shared resolver must not pick one of those for them."""
        _stub_config(monkeypatch, deploy_branch="main")

        factory = await db.resolve_pnl_history_session_factory()
        assert factory is None

    @pytest.mark.asyncio
    async def test_enabled_runs_self_check_once_and_returns_ro_factory(self, monkeypatch):
        _stub_config(
            monkeypatch, deploy_branch="dev",
            cap_in_dev={"pnl_history_read_from_prod": True},
        )
        _stub_secrets(monkeypatch, {
            "pnl_history_ro_db_user": "ramboq_pnl_ro",
            "pnl_history_ro_db_password": "x",
            "db_user": "rambo_admin",
        })
        # [SELECT-check -> True, write-check -> False]: the self-check now
        # issues two sequential queries.
        fake_ro = _FakeSessionCtx(scalar_values=[True, False])
        monkeypatch.setattr(db, "_build_pnl_history_ro_sessionmaker", lambda: fake_ro)

        factory = await db.resolve_pnl_history_session_factory()
        assert factory is fake_ro
        assert len(fake_ro.executed) == 2  # self-check ran exactly once (2 queries)

        # A second call must NOT re-run the self-check.
        factory2 = await db.resolve_pnl_history_session_factory()
        assert factory2 is fake_ro
        assert len(fake_ro.executed) == 2

    @pytest.mark.asyncio
    async def test_self_check_finds_write_privilege_raises_unavailable(self, monkeypatch):
        """Empirical, not configuration-trusting: even with every gate
        passed, a role that CAN write is refused."""
        _stub_config(
            monkeypatch, deploy_branch="dev",
            cap_in_dev={"pnl_history_read_from_prod": True},
        )
        _stub_secrets(monkeypatch, {
            "pnl_history_ro_db_user": "ramboq_pnl_ro",
            "pnl_history_ro_db_password": "x",
            "db_user": "rambo_admin",
        })
        # [SELECT-check -> True, write-check -> True]: role can also write.
        fake_ro = _FakeSessionCtx(scalar_values=[True, True])
        monkeypatch.setattr(db, "_build_pnl_history_ro_sessionmaker", lambda: fake_ro)

        with pytest.raises(db.PnlHistorySourceUnavailable):
            await db.resolve_pnl_history_session_factory()

    @pytest.mark.asyncio
    async def test_self_check_finds_no_select_privilege_raises_unavailable(self, monkeypatch):
        """The missing-grant case: the role can't even SELECT. Caught
        at self-check time, not left to surface as a confusing
        permission-denied error from the first real query."""
        _stub_config(
            monkeypatch, deploy_branch="dev",
            cap_in_dev={"pnl_history_read_from_prod": True},
        )
        _stub_secrets(monkeypatch, {
            "pnl_history_ro_db_user": "ramboq_pnl_ro",
            "pnl_history_ro_db_password": "x",
            "db_user": "rambo_admin",
        })
        fake_ro = _FakeSessionCtx(scalar_values=[False])  # SELECT-check -> False
        monkeypatch.setattr(db, "_build_pnl_history_ro_sessionmaker", lambda: fake_ro)

        with pytest.raises(db.PnlHistorySourceUnavailable):
            await db.resolve_pnl_history_session_factory()

    @pytest.mark.asyncio
    async def test_connection_failure_raises_unavailable_never_falls_back_silently(
        self, monkeypatch,
    ):
        """A connection/auth failure on the cross-db path must surface
        as `PnlHistorySourceUnavailable`, never silently resolve to the
        local (possibly empty) `async_session` — that would read as a
        false 'no history' per this codebase's missing-vs-zero
        convention."""
        _stub_config(
            monkeypatch, deploy_branch="dev",
            cap_in_dev={"pnl_history_read_from_prod": True},
        )
        _stub_secrets(monkeypatch, {
            "pnl_history_ro_db_user": "ramboq_pnl_ro",
            "pnl_history_ro_db_password": "x",
            "db_user": "rambo_admin",
        })

        def _boom():
            raise ConnectionRefusedError("prod postgres unreachable")

        monkeypatch.setattr(db, "_build_pnl_history_ro_sessionmaker", _boom)

        with pytest.raises(db.PnlHistorySourceUnavailable):
            await db.resolve_pnl_history_session_factory()


class TestGetAccumulatedPnlSessionSelection:
    """`get_accumulated_pnl()` — the `use_local_session` escape hatch
    and its default routing through `resolve_pnl_history_session_factory()`."""

    @pytest.mark.asyncio
    async def test_use_local_session_bypasses_the_gate_entirely(self, monkeypatch):
        """`reconcile_against_daily_book()`'s own safety requirement:
        forcing the local session must not even consult the cross-db
        gate (so it behaves identically regardless of the dev flag)."""
        from backend.api.algo import pnl_history

        _stub_config(monkeypatch, deploy_branch="dev", cap_in_dev={
            "pnl_history_read_from_prod": True,
        })
        _stub_secrets(monkeypatch, {
            "pnl_history_ro_db_user": "ramboq_pnl_ro",
            "pnl_history_ro_db_password": "x",
            "db_user": "rambo_admin",
        })

        called = {"resolve": False}

        async def _should_not_be_called():
            called["resolve"] = True
            raise AssertionError("gate must not be consulted when use_local_session=True")

        monkeypatch.setattr(db, "resolve_pnl_history_session_factory", _should_not_be_called)
        fake_local = _FakeSessionCtx(scalar_value=None)

        async def _fake_execute(stmt):
            class _R:
                def all(self):
                    return []
            return _R()
        fake_local.execute = _fake_execute  # type: ignore[assignment]
        monkeypatch.setattr(db, "async_session", fake_local)

        result = await pnl_history.get_accumulated_pnl(use_local_session=True)
        assert called["resolve"] is False
        assert result["overall_total"] == 0.0

    @pytest.mark.asyncio
    async def test_resolver_returns_none_falls_back_to_local_async_session(self, monkeypatch):
        """The disabled case (prod, or dev with the flag off): the
        resolver returns `None`, and `get_accumulated_pnl()` must fall
        back to its OWN fresh re-import of `backend.api.database.
        async_session` — exactly the pre-existing per-call-site import
        convention, so a test's `monkeypatch.setattr("backend.api.
        database.async_session", fake)` keeps working."""
        from backend.api.algo import pnl_history

        async def _fake_resolver_returns_none():
            return None

        monkeypatch.setattr(db, "resolve_pnl_history_session_factory", _fake_resolver_returns_none)

        fake_local = _FakeSessionCtx()

        async def _fake_execute(stmt):
            class _R:
                def all(self):
                    return []
            return _R()
        fake_local.execute = _fake_execute  # type: ignore[assignment]
        monkeypatch.setattr(db, "async_session", fake_local)

        result = await pnl_history.get_accumulated_pnl()
        assert result["overall_total"] == 0.0

    @pytest.mark.asyncio
    async def test_default_routes_through_resolver(self, monkeypatch):
        from backend.api.algo import pnl_history

        resolved = {"factory": None}

        async def _fake_resolver():
            async def _fake_execute(stmt):
                class _R:
                    def all(self):
                        return []
                return _R()

            ctx = _FakeSessionCtx()
            ctx.execute = _fake_execute  # type: ignore[assignment]
            resolved["factory"] = ctx
            return ctx

        monkeypatch.setattr(db, "resolve_pnl_history_session_factory", _fake_resolver)

        result = await pnl_history.get_accumulated_pnl()
        assert resolved["factory"] is not None
        assert result["overall_total"] == 0.0

    @pytest.mark.asyncio
    async def test_resolver_unavailable_propagates_to_caller(self, monkeypatch):
        """A route handler relies on this propagating so it can map the
        exception to an explicit 503 — confirm it is not swallowed."""
        from backend.api.algo import pnl_history

        async def _fake_resolver():
            raise db.PnlHistorySourceUnavailable("boom")

        monkeypatch.setattr(db, "resolve_pnl_history_session_factory", _fake_resolver)

        with pytest.raises(db.PnlHistorySourceUnavailable):
            await pnl_history.get_accumulated_pnl()


class TestHistoryRouteDegradesTo503:
    """`routes/history.py`'s shared helpers (`_hist_pnl_history_session`,
    `_hist_call_pnl_source`) must convert `PnlHistorySourceUnavailable`
    into an explicit HTTP 503 — never a silently-empty result."""

    @pytest.mark.asyncio
    async def test_hist_pnl_history_session_none_falls_back_to_historys_own_async_session(
        self, monkeypatch,
    ):
        """The disabled case: `_hist_pnl_history_session()` must return
        THIS module's (`history.py`'s) own `async_session` attribute,
        not `database.py`'s — this is the exact bound-name gotcha
        `console_session_factory`'s own fixture comment documents."""
        from backend.api.routes import history as history_mod

        async def _fake_resolve_none():
            return None

        monkeypatch.setattr(history_mod, "resolve_pnl_history_session_factory", _fake_resolve_none)
        fake_history_local = _FakeSessionCtx()
        monkeypatch.setattr(history_mod, "async_session", fake_history_local)

        factory = await history_mod._hist_pnl_history_session()
        assert factory is fake_history_local

    @pytest.mark.asyncio
    async def test_hist_pnl_history_session_maps_to_503(self, monkeypatch):
        from litestar.exceptions import HTTPException
        from backend.api.routes import history as history_mod

        async def _fake_resolve():
            raise db.PnlHistorySourceUnavailable("prod unreachable")

        monkeypatch.setattr(history_mod, "resolve_pnl_history_session_factory", _fake_resolve)

        with pytest.raises(HTTPException) as exc_info:
            await history_mod._hist_pnl_history_session()
        assert exc_info.value.status_code == 503

    @pytest.mark.asyncio
    async def test_hist_call_pnl_source_maps_to_503(self, monkeypatch):
        from litestar.exceptions import HTTPException
        from backend.api.routes import history as history_mod

        async def _boom():
            raise db.PnlHistorySourceUnavailable("prod unreachable")

        with pytest.raises(HTTPException) as exc_info:
            await history_mod._hist_call_pnl_source(_boom)
        assert exc_info.value.status_code == 503

    @pytest.mark.asyncio
    async def test_hist_call_pnl_source_passes_through_on_success(self, monkeypatch):
        from backend.api.routes import history as history_mod

        async def _ok():
            return {"overall_total": 123.0}

        result = await history_mod._hist_call_pnl_source(_ok)
        assert result == {"overall_total": 123.0}


class TestWritersNeverUseTheCrossDbFactory:
    """Source-grep pin: no write path (`ingest_rows`, `ingest_pnl_summary_row`,
    the two scraper scripts' own write call sites) may import or call
    `resolve_pnl_history_session_factory()` / the read-only sessionmaker
    builder — this mechanism is READ-ONLY by construction, and a writer
    accidentally routed through it would simply fail against the
    SELECT-only grant, but it must never be wired in the first place."""

    def test_pnl_history_writers_do_not_reference_the_ro_resolver(self):
        import inspect
        from backend.api.algo import pnl_history

        for name in ("ingest_rows", "ingest_pnl_summary_row"):
            fn = getattr(pnl_history, name)
            src = inspect.getsource(fn)
            assert "resolve_pnl_history_session_factory" not in src
            assert "_build_pnl_history_ro_sessionmaker" not in src

    def test_scraper_scripts_write_paths_use_plain_async_session(self):
        import pathlib

        _REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
        for rel in ("scripts/kite_console_pnl_sync.py", "scripts/dhan_pnl_sync.py"):
            text = (_REPO_ROOT / rel).read_text(encoding="utf-8")
            assert "resolve_pnl_history_session_factory" not in text
            assert "_build_pnl_history_ro_sessionmaker" not in text


class TestQueryTimeFailureTranslation:
    """A connection/schema failure that happens AFTER the one-time
    self-check has already passed — a prod Postgres restart, a
    schema-drift column mismatch, a mid-query timeout. These must still
    surface as `PnlHistorySourceUnavailable` (-> HTTP 503), never a raw,
    unmapped exception. Exercises the REAL `_PnlHistoryReadOnlySession`
    class against a REAL (SQLite in-memory) engine — not a hand-rolled
    fake — so the translation is proven against genuine SQLAlchemy
    exception types, not a mocked stand-in."""

    @pytest.fixture
    async def _ro_session_factory_bad_schema(self):
        """A `_PnlHistoryReadOnlySession`-backed factory bound to an
        engine with NO `broker_pnl_history` table at all — the cleanest
        stand-in for "prod's schema doesn't match this dev-branch code's
        ORM model yet" (a real `select(BrokerPnlHistory...)` against a
        missing/mismatched table raises a real `OperationalError`, a
        `DBAPIError` subclass, exactly as it would against real
        Postgres schema drift)."""
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
        factory = async_sessionmaker(
            engine, class_=db._PnlHistoryReadOnlySession, expire_on_commit=False,
        )
        yield factory
        await engine.dispose()

    @pytest.mark.asyncio
    async def test_schema_drift_query_raises_source_unavailable(
        self, _ro_session_factory_bad_schema,
    ):
        from sqlalchemy import select
        from backend.api.models import BrokerPnlHistory

        with pytest.raises(db.PnlHistorySourceUnavailable):
            async with _ro_session_factory_bad_schema() as s:
                await s.execute(select(BrokerPnlHistory))

    @pytest.mark.asyncio
    async def test_local_session_class_never_translates_its_own_errors(self):
        """Defence against the mirror mistake: the LOCAL path's own
        `AsyncSession` (never `_PnlHistoryReadOnlySession`) must raise
        its real exception unchanged — proving the translation is
        scoped to the read-only class, not accidentally global."""
        from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
        from sqlalchemy import select
        from sqlalchemy.exc import OperationalError
        from backend.api.models import BrokerPnlHistory

        engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        with pytest.raises(OperationalError):
            async with factory() as s:
                await s.execute(select(BrokerPnlHistory))
        await engine.dispose()

    @pytest.mark.asyncio
    async def test_route_handler_maps_a_later_query_failure_to_503(
        self, monkeypatch, _ro_session_factory_bad_schema,
    ):
        """End-to-end through the actual `/tradebook` route handler: the
        self-check is bypassed directly (simulating "already ran and
        passed, in an earlier request"), and the route's own query
        against the schema-drifted factory must come back as an HTTP
        503, not a raw 500."""
        from litestar.exceptions import HTTPException
        from backend.api.routes.history import HistoryController

        async def _fake_resolve():
            return _ro_session_factory_bad_schema

        monkeypatch.setattr(
            "backend.api.routes.history.resolve_pnl_history_session_factory",
            _fake_resolve,
        )

        with pytest.raises(HTTPException) as exc_info:
            await HistoryController.list_tradebook.fn(None)
        assert exc_info.value.status_code == 503
