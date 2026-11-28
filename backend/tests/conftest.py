"""
Shared test fixtures for RamboQuant backend tests.

Provides:
  - AsyncTestClient for Litestar routes (with DB init bypassed)
  - Demo and admin request mocking
  - Singleton cleanup (Connections, SimDriver, PaperEngine)
  - Database session isolation
"""

import os
import sys
import pytest
import pytest_asyncio
from unittest.mock import MagicMock, AsyncMock, patch
from litestar.testing import AsyncTestClient

from backend.shared.helpers.singleton_base import SingletonBase

# Mark pytest as running so any code that checks can skip DB init
os.environ['PYTEST_RUNNING'] = '1'


@pytest.fixture(autouse=True)
def _alert_transport_opt_in(request, monkeypatch):
    """Set RAMBOQ_ALERT_TRANSPORT_OK=1 only for tests explicitly marked
    `@pytest.mark.alert_transport` — the escape hatch for
    pytest_alert_transport_blocked(). Uses monkeypatch (not a direct
    os.environ assignment) so the override is undone after each test
    and can never leak into later tests in the same session."""
    if request.node.get_closest_marker("alert_transport") is not None:
        monkeypatch.setenv("RAMBOQ_ALERT_TRANSPORT_OK", "1")


@pytest_asyncio.fixture
async def app(request):
    """Get the Litestar app instance for testing.

    Creates a test-mode Litestar app by patching out the DB initialization
    and background task startup. The real app's route handlers are preserved,
    but expensive startup operations are skipped.
    """
    # Create no-op async functions for startup/shutdown tasks
    async def noop():
        pass

    # Patch the imports in app.py BEFORE it's imported (if not already)
    with patch('backend.api.app.init_db', new=noop), \
         patch('backend.api.app._rebuild_broker_connections', new=noop), \
         patch('backend.api.app.bg_startup', new=noop), \
         patch('backend.api.app.bg_shutdown', new=noop):

        # Import the app (will use the patched functions)
        from backend.api.app import app as litestar_app

        # Additionally patch the app's on_startup/on_shutdown to be empty
        # in case the patch above didn't work
        litestar_app.on_startup = []
        litestar_app.on_shutdown = []

        yield litestar_app


@pytest_asyncio.fixture
async def async_client(app):
    """Async test client for the Litestar app.

    The app's startup handlers have been patched to skip database initialization
    and background tasks. Routes that require DB access should mock the relevant
    session/model methods.
    """
    async with AsyncTestClient(app=app) as client:
        yield client


@pytest.fixture
def reset_singletons():
    """
    Reset all singleton instances before and after a test.
    Call this fixture to wipe Connections, SimDriver, PaperEngine, etc.
    """
    # Clear all singleton instances
    SingletonBase._instances.clear()
    yield
    # Clean up after test
    SingletonBase._instances.clear()


@pytest.fixture(autouse=True)
def _reset_preflight_instruments_cache():
    """R1 test-isolation fix — `run_preflight` now caches
    `broker.instruments(exchange)` behind a real 5s TTL keyed by
    `account:exchange` (see `actions_preflight.py:_preflight_fetch_instruments`).
    Several preflight test modules reuse the same account/exchange
    across test functions with DIFFERENT mocked `instruments()`
    content within the same pytest process; without a per-test purge,
    a later test could observe an earlier test's stale cached dump.
    Narrowly scoped to the `preflight_instr:` key prefix only — does
    NOT do a blanket `_store.clear()`, since other test modules may
    seed `_store["instruments"]` via a module/class-scoped fixture and
    a full wipe could break that."""
    from backend.api import cache as _cache_mod
    _PREFIX = "preflight_instr:"

    def _purge():
        for k in [k for k in _cache_mod._store if k.startswith(_PREFIX)]:
            _cache_mod._store.pop(k, None)
        for k in [k for k in _cache_mod._locks if k.startswith(_PREFIX)]:
            _cache_mod._locks.pop(k, None)

    _purge()
    yield
    _purge()


def _reset_auth_nav_caches_if_loaded() -> None:
    """Reset auth.py's `_NAV_CACHE` / `_NAV_LAST_GOOD` ONLY when that
    module is already imported in this process — never imports it
    ourselves. This autouse fixture runs before/after EVERY test in the
    suite; unconditionally importing `backend.api.routes.auth` here
    would force it (and its own import chain) onto every test module's
    collection, a new import-order dependency this reset doesn't need to
    introduce (the module-level dicts don't exist to leak until
    something else has already imported auth.py)."""
    mod = sys.modules.get("backend.api.routes.auth")
    if mod is None:
        return
    mod._NAV_CACHE.update(ts=0.0, value=None)
    mod._NAV_LAST_GOOD.update(ts=0.0, value=None)


@pytest.fixture(autouse=True)
def _reset_auth_nav_module_caches():
    """`auth.py`'s `_NAV_CACHE` / `_NAV_LAST_GOOD` are module-level state
    (2026-09-27 council audit) — without a global autouse reset, one
    test's populated `_NAV_LAST_GOOD` can leak into ANY later test in the
    same pytest process (not just within one test file) and mask a real
    regression, since freeze-on-understated changes returned VALUES, not
    only the `stale` flag. Reset before AND after every test."""
    _reset_auth_nav_caches_if_loaded()
    yield
    _reset_auth_nav_caches_if_loaded()


@pytest.fixture(autouse=True)
def _reset_nse_holiday_json_memo():
    """`broker_apis._fetch_nse_holiday_master_json()`'s short-TTL memo
    (2026-10-20 fix) is process-global and keyless by design — it exists
    to collapse two real calls MILLISECONDS apart in production, not to
    survive a whole test run. Without a global autouse reset, any test
    anywhere in the suite that mocks `requests.get` for this endpoint
    (several do, across multiple files) can warm the memo, and a
    DIFFERENT test running within the 5s TTL window silently gets the
    FIRST test's stale mocked response instead of exercising its own
    mock — confirmed live: this broke 3 pre-existing tests in
    `test_broker_apis_coverage.py` the first time this memo shipped,
    purely from test execution order. Reset before AND after every test,
    unconditionally — `broker_apis` is already a normal, widely-imported
    module with no special import-order sensitivity to defer for."""
    from backend.brokers import broker_apis
    broker_apis._NSE_HOLIDAY_JSON_MEMO.clear()
    yield
    broker_apis._NSE_HOLIDAY_JSON_MEMO.clear()


@pytest.fixture(autouse=True)
def _reset_quote_batch_cache():
    """`quote.py:_get_cached_batch_quote`'s 2s TTL `get_or_fetch` cache
    (keyed `"quote_batch:" + sha1(sorted broker keys)`) is the same bug
    class as `_NSE_HOLIDAY_JSON_MEMO` above — process-global, keyed only
    on the symbol set, with no test-scoped reset. Two DIFFERENT test
    modules independently exercising `batch_quote`'s open-market path for
    the same symbol (e.g. "NSE:RELIANCE") within the 2s TTL window can
    silently observe each other's mocked broker response instead of their
    own, purely from pytest's execution order/speed on a given run —
    reproduced deterministically in this repo's own test run: an
    unrelated fix elsewhere (correcting two mismatched `patch()` targets)
    nudged `test_batch_quote_non_virtual_passthrough`'s timing into this
    exact collision with `test_batch_quote_open_calls_broker`, confirmed
    by code inspection of `_get_cached_batch_quote`'s cache-key logic (not
    independently verified against an unmodified baseline run — stash/
    worktree verification was unavailable in that session). Narrowly
    scoped to the `quote_batch:` prefix only, matching the
    `preflight_instr:` precedent above — never a blanket `_store.clear()`."""
    from backend.api import cache as _cache_mod
    _PREFIX = "quote_batch:"

    def _purge():
        for k in [k for k in _cache_mod._store if k.startswith(_PREFIX)]:
            _cache_mod._store.pop(k, None)
        for k in [k for k in _cache_mod._locks if k.startswith(_PREFIX)]:
            _cache_mod._locks.pop(k, None)

    _purge()
    yield
    _purge()


@pytest.fixture(autouse=True)
def _reset_mcx_instrument_indexes():
    """`derivatives._instrument_index()` / `_mcx_futures_by_root_index()`
    (2026-11-28, the MCX option→future resolver unification) cache by
    `id(items)`, bounded to 2 entries each — the same convention as the
    REAL, long-lived, TTL-backed instruments cache this is meant to sit
    behind. `id()` is only unique for an object's LIFETIME: across many
    short-lived `MagicMock`/`SimpleNamespace`-based fixture lists in a
    single pytest process, CPython can and does reuse a freed list's
    memory address for a brand-new one — confirmed live via a
    reproduced cross-file failure (`test_mcx_bimonthly_option_
    underlying_spot_key.py` run together with `test_expiry_close_
    release_part_c.py`) where a later test's `items` fixture got a
    STALE index built for an earlier, already-collected test's fixture
    that happened to land at the same id.

    Both cache functions now store `(items, index)` and only honour a
    hit when `entry[0] is items` — a reused id degrades to a clean
    rebuild instead of a silently wrong answer, which is the real
    correctness fix (this resolver sits on the real-money MCX netting
    path). That identity check does NOT make this reset redundant: a
    test can still observe a slower rebuild (not a wrong answer) if the
    bound-2 dict happens to hold an unrelated entry, and keeping this
    reset matches the same hygiene precedent as the `preflight_instr:`/
    `quote_batch:`/NSE-holiday-memo resets above. Reset before AND
    after every test."""
    from backend.api.algo import derivatives as deriv
    deriv._INSTRUMENT_INDEX_BY_ID.clear()
    deriv._MCX_FUT_BY_ROOT_INDEX_BY_ID.clear()
    yield
    deriv._INSTRUMENT_INDEX_BY_ID.clear()
    deriv._MCX_FUT_BY_ROOT_INDEX_BY_ID.clear()


@pytest.fixture(autouse=True)
def _reset_close_time_for_exchange_cache():
    """`date_time_utils.close_time_for_exchange()`'s `_CLOSE_TIME_CACHE`
    (P3-4, 2026-11-27) is the same bug class as `_NSE_HOLIDAY_JSON_MEMO`
    / the quote-batch cache above — process-global, keyed on (exchange,
    date) with no test-scoped reset. A test that patches
    `market_segments` config or `mcx_non_agri_close_time()` for a given
    (exchange, date) pair and asserts a resolved close time would
    otherwise silently read back a DIFFERENT, earlier test's cached
    value for that exact same pair. Reset before AND after every test."""
    from backend.shared.helpers.date_time_utils import clear_close_time_cache
    clear_close_time_cache()
    yield
    clear_close_time_cache()


@pytest.fixture
def stub_kite_connection():
    """
    Create a stub KiteConnection-like object with minimal attributes
    needed by the broker code paths. Returns a dict mapping account
    ID to the stub so tests can patch Connections().conn.

    `spec=KiteConnection` makes the mock satisfy `isinstance(c,
    KiteConnection)` checks — the postback HMAC handler filters
    candidates to Kite-only connections by class, so a plain MagicMock
    would be silently skipped (sig_valid stays False → 401).
    """
    from backend.brokers.connections import KiteConnection
    stub = MagicMock(spec=KiteConnection)
    stub._api_secret = "test_secret_123"
    stub.api_secret = "test_secret_123"   # mirrors the public property on KiteConnection
    stub.get_kite_conn = MagicMock(return_value=MagicMock())
    return {"ZG0790": stub}


@pytest.fixture
def stub_connections(reset_singletons, stub_kite_connection):
    """
    Patch the Connections singleton with stub KiteConnections.
    Tests can use this to avoid hitting real Kite API.
    """
    from backend.brokers.connections import Connections
    conn = Connections()
    conn.conn = stub_kite_connection
    return conn


