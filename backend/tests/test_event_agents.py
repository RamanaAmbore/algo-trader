"""Event agents: match, render, per-channel send, capability gate, failure isolation, startup scope."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.api.algo import event_agents
from backend.api.algo.agent_evaluator import validate
from backend.api.algo.grammar_registry import REGISTRY
from backend.api.algo.grammar_tokens import channel_log as _channel_log_mod


# Literal, not read off `event_agents.FILL_AGENT["events"]` — that key no
# longer exists post-routing-tree-migration (channel selection moved to
# `alert_routing.py`'s per-slug override table). This generic test
# double uses slug "t" (not a real seeded slug), so an explicit non-empty
# `events` list here is what makes `alert_routing.resolve_channels()`
# return it outright (step 1 of its precedence order) without needing a
# real per-slug/tier match — exactly the same channel list FILL_AGENT's
# own dict used to carry directly, kept here only because these generic
# dispatch-mechanics tests don't care about the exact channel set, only
# that dispatch has SOMETHING real to iterate.
_DEFAULT_TEST_EVENTS = [{"channel": "telegram", "enabled": True}]


def _agent(events=None, actions=None, conditions=None):
    return SimpleNamespace(
        slug="t", conditions=conditions or event_agents.FILL_AGENT["conditions"],
        events=events if events is not None else _DEFAULT_TEST_EVENTS,
        actions=actions if actions is not None else event_agents.FILL_AGENT["actions"],
    )


def _rec(mode="live", tags=("orders", "alert"), level="INFO", **extra):
    # 2026-10-25 tag-unification: default tags include "alert" so this
    # generic helper's record still matches `_agent()`'s default
    # conditions (read live off `event_agents.FILL_AGENT["conditions"]`,
    # now tag="alert") — these tests are about dispatch mechanics, not
    # FILL_AGENT's specific config.
    base = dict(order_id=1, account="A", symbol="X", exchange="NSE", transaction_type="BUY",
                quantity=1, fill_price=10.0, product="CNC", mode=mode, alert_event="filled")
    base.update(extra)
    return {"ts": datetime(2026, 10, 6, 4, 45, 30, tzinfo=timezone.utc), "level": level,
            "tags": list(tags), "extra": base}


@pytest.fixture
def senders(monkeypatch):
    import backend.shared.helpers.utils as u
    calls = {"ntfy": [], "tg": []}
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    monkeypatch.setitem(event_agents.CHANNELS, "ntfy",
                        ("ntfy", lambda t, b, *_: calls["ntfy"].append((t, b))))
    monkeypatch.setitem(event_agents.CHANNELS, "telegram",
                        ("telegram", lambda t, b, *_: calls["tg"].append((t, b))))
    return calls


_TG_NTFY_EVENTS = [{"channel": "telegram", "enabled": True}, {"channel": "ntfy", "enabled": True}]


@pytest.mark.asyncio
async def test_live_fill_record_sends_to_both_channels(senders):
    """2026-10-23 chase robustness (fix #4) — FILL_AGENT's own stored
    `events` no longer includes ntfy (a fill is FYI, never action-
    required); this test is about generic 2-channel dispatch mechanics,
    not FILL_AGENT's specific config, so it supplies its own explicit
    telegram+ntfy `events` list instead of relying on FILL_AGENT's."""
    agent = _agent(events=_TG_NTFY_EVENTS)
    sent = await event_agents.dispatch([_rec()], [agent])
    assert sent == 2
    assert [t for t, _ in senders["ntfy"]] == ["Order filled: BUY 1 X"]
    assert len(senders["tg"]) == 1


@pytest.mark.asyncio
async def test_paper_fill_record_is_not_sent(senders):
    assert await event_agents.dispatch([_rec(mode="paper")], [_agent()]) == 0
    assert senders == {"ntfy": [], "tg": []}


@pytest.mark.asyncio
async def test_non_order_record_is_not_sent(senders):
    assert await event_agents.dispatch([_rec(tags=("broker",))], [_agent()]) == 0


@pytest.mark.asyncio
async def test_disabled_channel_entry_is_skipped(senders):
    agent = _agent(events=[{"channel": "telegram", "enabled": False}, {"channel": "ntfy", "enabled": True}])
    await event_agents.dispatch([_rec()], [agent])
    assert len(senders["ntfy"]) == 1 and senders["tg"] == []


@pytest.mark.asyncio
async def test_capability_off_sends_nothing(monkeypatch, senders):
    import backend.shared.helpers.utils as u
    monkeypatch.setattr(u, "is_enabled", lambda cap: False)
    assert await event_agents.dispatch([_rec()], [_agent()]) == 0


@pytest.mark.asyncio
async def test_agent_without_render_key_is_ignored(senders):
    assert await event_agents.dispatch([_rec()], [_agent(actions=[])]) == 0


@pytest.mark.asyncio
async def test_one_failing_channel_does_not_block_the_other(monkeypatch, senders, capsys):
    def boom(t, b, *_):
        raise RuntimeError("ntfy down")

    monkeypatch.setitem(event_agents.CHANNELS, "ntfy", ("ntfy", boom))
    agent = _agent(events=_TG_NTFY_EVENTS)  # see _TG_NTFY_EVENTS comment above
    sent = await event_agents.dispatch([_rec()], [agent])
    assert sent == 1 and len(senders["tg"]) == 1
    assert "ntfy send failed" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_dispatch_rows_swallows_load_errors(monkeypatch, capsys):
    async def broken():
        raise RuntimeError("db down")

    monkeypatch.setattr(event_agents, "load_agents", broken)
    await event_agents.dispatch_rows([_rec()])
    assert "dispatch failed" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 2026-12 robustness fix (P1) — per-record / per-agent fault isolation.
#
# Before this fix, a RuntimeError raised while evaluating/rendering ONE
# agent against ONE record propagated out of `_dispatch_agent`'s loop
# with no try/except anywhere in the chain, which in turn aborted
# `dispatch()`'s own loop over every OTHER agent in the batch (up to
# 500 rows per flush) — including unrelated, potentially
# action-required alerts — and skipped the unrouted-alert catch-all
# entirely for that flush.
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_one_failing_agent_does_not_block_other_agents_in_the_same_batch(monkeypatch, senders):
    """A middle agent's render blowing up must not stop the agent before
    it or the agent after it from still dispatching in the same batch —
    and the failure must be logged, not silently swallowed."""
    def boom(_rec):
        raise RuntimeError("render exploded")

    monkeypatch.setitem(event_agents.RENDERS, "boom_renderer", boom)

    agent1 = _agent(events=_TG_NTFY_EVENTS)
    agent1.slug = "agent-1-ok"
    agent2 = _agent(events=_TG_NTFY_EVENTS, actions=[{"type": "render", "render": "boom_renderer"}])
    agent2.slug = "agent-2-boom"
    agent3 = _agent(events=_TG_NTFY_EVENTS)
    agent3.slug = "agent-3-ok"

    logged = []
    monkeypatch.setattr(
        event_agents, "_EVENTS_LOGGER",
        SimpleNamespace(error=lambda msg, **k: logged.append(msg), warning=lambda msg, **k: None),
    )

    sent = await event_agents.dispatch([_rec()], [agent1, agent2, agent3])

    # agent1 and agent3 each send telegram+ntfy (2 each); agent2 sends 0.
    assert sent == 4
    assert len(senders["tg"]) == 2
    assert len(senders["ntfy"]) == 2
    assert any("agent-2-boom" in m for m in logged)


@pytest.mark.asyncio
async def test_unrouted_catch_all_still_fires_after_an_earlier_agent_raises(monkeypatch):
    """The unrouted-alert catch-all must still run for a record matching
    zero agents, even when a DIFFERENT agent's render blew up on an
    earlier record in the same batch."""
    from backend.shared.helpers import utils as u
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})

    def boom(_rec):
        raise RuntimeError("render exploded")

    monkeypatch.setitem(event_agents.RENDERS, "boom_renderer", boom)
    boom_agent = _agent(events=_TG_NTFY_EVENTS, actions=[{"type": "render", "render": "boom_renderer"}])
    boom_agent.slug = "agent-boom"

    async def load():
        return [boom_agent]

    monkeypatch.setattr(event_agents, "load_agents", load)

    captured = []
    monkeypatch.setattr(event_agents, "_emit_unrouted_self_alert", lambda rec: captured.append(rec))

    boom_rec = _rec()  # matches boom_agent's conditions -> raises on render
    # Alert-shaped (ERROR + a known alert tag) but does NOT match
    # boom_agent's `where: {alert_event: "filled", mode: "live"}` leaf.
    unrouted_rec = _rec(level="ERROR", alert_event="not_filled")

    await event_agents.dispatch_rows([boom_rec, unrouted_rec])

    # `dispatch_rows` rebuilds each row dict (merging in `_bulk`), so the
    # captured record is a copy, not the same object — compare by content.
    assert len(captured) == 1
    assert captured[0]["extra"]["alert_event"] == "not_filled"


@pytest.mark.asyncio
async def test_load_agents_serves_stale_cache_on_db_error(monkeypatch):
    """A transient DB error past the cache's TTL must not propagate out
    of `load_agents()` — it falls back to the last-known-good cached
    agent list (same LKG convention this codebase already uses for
    per-account broker data) rather than raising, which would otherwise
    make `dispatch_rows()`'s own top-level try/except drop the entire
    row batch."""
    import backend.api.database as db

    stale_agents = [SimpleNamespace(slug="stale-agent")]
    monkeypatch.setattr(event_agents, "_cache", {"at": float("-inf"), "agents": stale_agents})

    class _BrokenSession:
        async def execute(self, *_a, **_k):
            raise RuntimeError("db down")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(db, "async_session", lambda: _BrokenSession())

    logged = []
    monkeypatch.setattr(
        event_agents, "_EVENTS_LOGGER",
        SimpleNamespace(error=lambda msg, **k: logged.append(msg), warning=lambda msg, **k: None),
    )

    result = await event_agents.load_agents()

    assert result is stale_agents
    assert event_agents._cache["at"] == float("-inf")  # left untouched -> retries immediately next call
    assert any("load_agents" in m for m in logged)


def test_render_key_reads_the_render_action():
    assert event_agents._render_key(_agent()) == "fill"
    assert event_agents._render_key(_agent(actions=[{"type": "place_order"}])) is None


def test_fill_agent_condition_validates_against_a_registered_tag(monkeypatch):
    # 2026-10-25 tag-unification: FILL_AGENT's condition now matches on
    # "alert", not "orders" — the registry stub must carry the tag the
    # condition actually references.
    monkeypatch.setattr(REGISTRY, "log_tags", {"alert": {"table": "log_events"}})
    assert validate(event_agents.FILL_AGENT["conditions"]) == []


def test_fill_agent_is_seeded_as_an_event_agent_with_live_only_match():
    from backend.api.algo import alert_routing
    spec = event_agents.FILL_AGENT
    assert spec["conditions"]["log"]["where"] == {"alert_event": "filled", "mode": "live"}
    # 2026-10-23 chase robustness (fix #4) — a fill is FYI, never
    # action-required: ntfy removed from FILL_AGENT's own RESOLVED
    # channel list (cosmetic — the real enforcement is the binary
    # action_required gate in _dispatch_record_channels, which skips
    # ntfy for every fill record regardless of this list's content).
    #
    # 2026-10 routing-tree plan — `spec` itself no longer carries an
    # `events` key; the real channel set now comes from
    # `alert_routing.resolve_channels()`'s per-slug override table.
    resolved = alert_routing.resolve_channels(
        name=spec["slug"], priority=spec.get("priority"), agent_events=spec.get("events", []))
    assert {c["channel"] for c in resolved} == {"telegram"}


@pytest.mark.asyncio
async def test_registered_renderer_is_used(monkeypatch, senders):
    monkeypatch.setitem(event_agents.RENDERS, "custom", lambda rec: ("T", "B"))
    agent = _agent(actions=[{"type": "render", "render": "custom"}], events=_TG_NTFY_EVENTS)
    await event_agents.dispatch([_rec()], [agent])
    # 2026-10-31 — trailing action-agent/alert-agent tag line appended
    # by `_send_channel` (see that function's own comment). `_rec()`'s
    # default `extra` has NEITHER an `agent_id` NOR an `agent_name` KEY
    # at all -> genuinely unknown, no fabricated "manual" (2026-11-08
    # audit fix — see `resolve_source()`'s own docstring); the action
    # slot is simply absent. Its `alert_event="filled"` resolves via the
    # real `ALERT_EVENT_DISPATCH` table to the fill detector's own slug
    # (via_-prefixed, item 10). 2026-11-06 — 4th slot is `_rec()`'s own
    # default level ("info").
    assert senders["ntfy"] == [("T", "B\n#via_fill_alert #info")]


@pytest.mark.asyncio
async def test_unknown_renderer_sends_nothing_and_reports_once(monkeypatch, senders, capsys):
    monkeypatch.setattr(event_agents, "_unknown_renders", set())
    agent = _agent(actions=[{"type": "render", "render": "nope"}])
    assert await event_agents.dispatch([_rec(), _rec()], [agent]) == 0
    assert capsys.readouterr().err.count("unknown renderer 'nope'") == 1


@pytest.mark.asyncio
async def test_dev_process_never_dispatches(monkeypatch, senders):
    """On a non-main branch, real notification channels (telegram/ntfy/
    email) never fire for an ordinary (non-'log') event-agent record.

    Behaviour change (fix for the Sprint 6 regression, see
    dispatch_rows's docstring): `load_agents()`/`dispatch()` ARE now
    called even on a non-main branch — the branch gate moved from a
    blanket row-level early-return to a per-channel filter, so 'log' can
    still fire for a record that carries it (see the mixed-channel tests
    below). This test now asserts the actual guarantee that matters:
    telegram/ntfy stay dark, not that load_agents is skipped."""
    from backend.shared.helpers import utils as u
    monkeypatch.setattr(u, "config", {"deploy_branch": "dev"})

    async def load():
        return [_agent()]

    monkeypatch.setattr(event_agents, "load_agents", load)
    await event_agents.dispatch_rows([_rec()])
    assert senders == {"ntfy": [], "tg": []}


@pytest.mark.asyncio
async def test_main_process_dispatches(monkeypatch):
    from backend.shared.helpers import utils as u
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
    called = []

    async def load():
        called.append(True)
        return []

    monkeypatch.setattr(event_agents, "load_agents", load)
    await event_agents.dispatch_rows([_rec()])
    assert called == [True]


@pytest.mark.asyncio
async def test_dev_origin_records_are_not_dispatched_on_prod(monkeypatch, senders):
    from backend.shared.helpers import utils as u
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
    seen = []

    async def load():
        return [SimpleNamespace(slug="x")]

    async def capture(records, agents):
        seen.extend(records)
        return 0

    monkeypatch.setattr(event_agents, "load_agents", load)
    monkeypatch.setattr(event_agents, "dispatch", capture)
    dev = _rec()
    dev["extra"]["origin"] = "dev"
    prod = _rec(msg="prod")
    prod["extra"]["origin"] = "main"
    await event_agents.dispatch_rows([dev, prod])
    assert [r["extra"].get("origin") for r in seen] == ["main"]


def test_seed_action_inserts_missing_and_keeps_current_rows():
    from types import SimpleNamespace
    from backend.api.algo.event_agents import seed_action, SEED_VERSION
    assert seed_action(None) == "insert"
    assert seed_action(SimpleNamespace(seed_version=SEED_VERSION)) == "keep"


def test_seed_action_updates_only_older_seed_versions():
    from types import SimpleNamespace
    from backend.api.algo.event_agents import seed_action
    assert seed_action(SimpleNamespace(seed_version=0), current_version=1) == "update"
    assert seed_action(SimpleNamespace(seed_version=1), current_version=2) == "update"
    assert seed_action(SimpleNamespace(seed_version=2), current_version=2) == "keep"


def test_seeded_agent_list_covers_every_constant():
    from backend.api.algo import event_agents as ea
    assert len(ea.SEEDED_AGENTS) == len({spec["slug"] for spec in ea.SEEDED_AGENTS})
    # 2026-10-25 alert-channel collapse: FILL_AGENT's own dict is KEPT,
    # byte-identical, as plain detector data (it feeds
    # `ALERT_EVENT_DISPATCH`) but is no longer a standalone seeded Agent
    # row. SUMMARY_AGENT stays dedicated (its own channel is
    # `telegram_info` + email, not generic). TELEGRAM_CHANNEL_AGENT is
    # one of the 3 new generic channel agents.
    assert ea.FILL_AGENT not in ea.SEEDED_AGENTS
    assert ea.SUMMARY_AGENT in ea.SEEDED_AGENTS
    assert ea.TELEGRAM_CHANNEL_AGENT in ea.SEEDED_AGENTS


def test_every_seeded_agent_passes_validation():
    from backend.api.algo import event_agents as ea
    for spec in ea.SEEDED_AGENTS:
        assert ea.validate_seed_spec(spec) == [], spec["slug"]


def test_every_live_seeded_agent_has_a_description():
    """2026-10-30 fix (operator: "alert agents don't have description") —
    the Automation page's collapsed-row detail line only renders when
    `row.description or row.group` is truthy. Every one of the 10 live
    `SEEDED_AGENTS` entries must carry real description text, or an
    alert-kind row on that page silently shows nothing."""
    from backend.api.algo import event_agents as ea
    for spec in ea.SEEDED_AGENTS:
        assert spec.get("description"), f"{spec['slug']} has no description"


@pytest.mark.asyncio
async def test_seed_event_agents_writes_description_on_insert():
    from backend.api.algo import event_agents as ea
    spec = ea.ERROR_AGENT

    class _FakeScalars:
        def all(self):
            return []

    class _FakeResult:
        def scalar_one_or_none(self):
            return None  # no existing row -> insert

        def scalars(self):
            return _FakeScalars()

    added = []

    class _FakeSession:
        async def execute(self, *_a, **_k):
            return _FakeResult()

        async def commit(self):
            pass

        def add(self, row):
            added.append(row)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    import backend.api.database as db
    with patch.object(ea, "SEEDED_AGENTS", (spec,)), \
         patch.object(db, "async_session", lambda: _FakeSession()):
        await ea.seed_event_agents()

    assert len(added) == 1
    assert added[0].description == spec["description"]


@pytest.mark.asyncio
async def test_seed_event_agents_writes_description_on_update():
    from backend.api.algo import event_agents as ea
    spec = ea.ERROR_AGENT
    row = SimpleNamespace(
        slug=spec["slug"], name=spec["name"], description="",
        status="active", kind="event", seed_version=0, seed_spec_hash=None,
        conditions=spec["conditions"], events=[], actions=spec["actions"], priority=None,
    )

    class _FakeScalars:
        def all(self):
            return []

    class _FakeResult:
        def scalar_one_or_none(self):
            return row

        def scalars(self):
            return _FakeScalars()

    class _FakeSession:
        async def execute(self, *_a, **_k):
            return _FakeResult()

        async def commit(self):
            pass

        def add(self, *_a, **_k):
            raise AssertionError("update must not insert")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    import backend.api.database as db
    with patch.object(ea, "SEEDED_AGENTS", (spec,)), \
         patch.object(db, "async_session", lambda: _FakeSession()):
        await ea.seed_event_agents()

    assert row.description == spec["description"]


@pytest.mark.asyncio
async def test_seed_event_agents_leaves_description_untouched_on_modified_skip():
    """Same protection `priority` already gets — an operator-edited row
    (its current conditions/events/actions no longer hash-match what
    seeding last wrote) must not have ANY of its content, description
    included, silently rewritten."""
    from backend.api.algo import event_agents as ea
    spec = ea.ERROR_AGENT
    stale_hash = ea.compute_seed_spec_hash(spec["conditions"], [], spec["actions"])
    row = SimpleNamespace(
        slug=spec["slug"], name=spec["name"], description="operator's own text",
        status="active", kind="event", seed_version=0, seed_spec_hash=stale_hash,
        conditions={"log": {"tag": "something-else"}}, events=[], actions=spec["actions"],
        priority=None,
    )

    class _FakeScalars:
        def all(self):
            return []

    class _FakeResult:
        def scalar_one_or_none(self):
            return row

        def scalars(self):
            return _FakeScalars()

    class _FakeSession:
        async def execute(self, *_a, **_k):
            return _FakeResult()

        async def commit(self):
            pass

        def add(self, *_a, **_k):
            raise AssertionError("modified_skip must not insert")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    import backend.api.database as db
    with patch.object(ea, "SEEDED_AGENTS", (spec,)), \
         patch.object(db, "async_session", lambda: _FakeSession()):
        await ea.seed_event_agents()

    assert row.description == "operator's own text"


def test_validation_reports_unknown_tag_renderer_and_channel():
    from backend.api.algo import event_agents as ea
    bad = {"slug": "x", "conditions": {"log": {"tag": "nope", "min_level": "INFO"}},
           "actions": [{"type": "render", "render": "missing"}],
           "events": [{"channel": "pager"}]}
    errs = ea.validate_seed_spec(bad)
    assert any("unknown log tag 'nope'" in e for e in errs)
    assert any("unknown renderer 'missing'" in e for e in errs)
    assert any("unknown channel" in e for e in errs)


def test_validation_reports_unknown_priority():
    """2026-10 routing-tree plan — a seeded agent's `priority` (the
    `alert_routing.py` matcher key) must be a recognised tier, or it
    would silently never match `_TIER_DEFAULTS` and fall straight
    through to the catch-all with no error reported anywhere."""
    from backend.api.algo import event_agents as ea
    bad = {"slug": "x", "conditions": {"log": {"tag": "orders", "min_level": "INFO"}},
           "actions": [{"type": "render", "render": "fill"}], "priority": "not-a-real-tier"}
    assert any("unknown priority" in e for e in ea.validate_seed_spec(bad))
    ok = {**bad, "priority": "high"}
    assert not any("unknown priority" in e for e in ea.validate_seed_spec(ok))
    no_priority = {k: v for k, v in bad.items() if k != "priority"}
    assert not any("unknown priority" in e for e in ea.validate_seed_spec(no_priority))


@pytest.mark.asyncio
async def test_simulated_records_are_skipped_unless_switch_on(monkeypatch):
    """A sim-mode record is now stamped `_log_only` (real channels
    suppressed, 'log' still eligible) rather than dropped outright, when
    `simulator.notify_during_run` is off. Behaviour change (fix for the
    Sprint 6 regression): the record still reaches `dispatch()` in both
    cases — only the stamped flag differs — so 'log' can fire during a
    sim run regardless of this setting (see the dedicated sim/log tests
    below)."""
    from backend.shared.helpers import utils as u
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
    seen = []

    async def load():
        return [SimpleNamespace(slug="x")]

    async def capture(records, agents):
        seen.extend(records)
        return 0

    monkeypatch.setattr(event_agents, "load_agents", load)
    monkeypatch.setattr(event_agents, "dispatch", capture)
    sim = _rec()
    sim["extra"]["sim_mode"] = True
    monkeypatch.setattr(event_agents, "_sim_notify_allowed", lambda: False)
    await event_agents.dispatch_rows([sim])
    assert len(seen) == 1 and seen[0]["_log_only"] is True
    seen.clear()
    monkeypatch.setattr(event_agents, "_sim_notify_allowed", lambda: True)
    await event_agents.dispatch_rows([sim])
    assert len(seen) == 1 and seen[0]["_log_only"] is False


def _breach_rec(channels, sim_mode=False):
    return {"ts": datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc), "level": "INFO",
            "logger": "backend.api.algo.events", "message": "x", "tags": ["info", "agent"],
            "extra": {"tags": ["agent"], "alert_event": "breach", "agent_slug": "loss-funds",
                      "agent_name": "Account funds gone negative", "condition_text": "cash < 0",
                      "channels": channels, "telegram_body": "Alert — Account funds gone negative",
                      "ntfy_body": "Alert — Account funds gone negative\nCondition: cash < 0",
                      "email_subject": "RamboQuant Agent: Account funds gone negative",
                      "email_body": "<html>cash</html>", "sim_mode": sim_mode}}


def _breach_agent():
    spec = event_agents.BREACH_AGENT
    return SimpleNamespace(slug=spec["slug"], **{k: spec[k] for k in ("conditions", "events", "actions")})


def _log_ch(sim_mode=False):
    """A 'log' channel entry shaped exactly like events.py's
    _classify_recorded_channel would pre-build onto a BREACH_AGENT record."""
    return {"channel": "log", "enabled": True, "gate": True,
            "log_line": "ALERT [loss-funds]: Account funds gone negative — cash < 0",
            "log_agent_slug": "loss-funds", "log_sim_mode": sim_mode}


# ═══════════════════════════════════════════════════════════════════════════
#  Regression coverage: 'log' must be exempt from the deploy-branch gate and
#  the simulator notify-during-run gate, while every other channel (telegram/
#  email/ntfy) keeps both gates exactly as before — including when 'log' and
#  a real channel share the SAME record (the actual Sprint 6 bug scenario).
# ═══════════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_log_only_record_fires_on_non_main_branch(monkeypatch):
    import backend.shared.helpers.utils as u
    from backend.shared.helpers import utils as cfg_u
    captured = []
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    monkeypatch.setattr(cfg_u, "config", {"deploy_branch": "dev"})
    # `_send_log_channel` (the 'log' channel sender) was relocated to
    # grammar_tokens/channel_log.py (Wave 1, DSL-token-unification plan,
    # Part B — channels); it reads its OWN module-level `_EVENTS_LOGGER`
    # (same real singleton object, but a separate attribute reference
    # for monkeypatch purposes), not `event_agents`'s.
    monkeypatch.setattr(
        _channel_log_mod, "_EVENTS_LOGGER",
        SimpleNamespace(warning=lambda msg, **k: captured.append(msg)),
    )

    async def load():
        return [_breach_agent()]

    monkeypatch.setattr(event_agents, "load_agents", load)
    await event_agents.dispatch_rows([_breach_rec([_log_ch()])])
    assert len(captured) == 1


@pytest.mark.asyncio
async def test_real_channels_do_not_fire_on_non_main_branch_regression_guard(monkeypatch):
    """Regression guard — the existing branch gate must still correctly
    block real notification channels; only 'log' is exempt."""
    import backend.shared.helpers.utils as u
    import backend.shared.helpers.alert_utils as au
    sent = []
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    monkeypatch.setattr(u, "config", {"deploy_branch": "dev"})
    monkeypatch.setattr(au, "_send_telegram", lambda msg, **k: sent.append(msg))

    async def load():
        return [_breach_agent()]

    monkeypatch.setattr(event_agents, "load_agents", load)
    tg_ch = {"channel": "telegram", "enabled": True, "gate": True}
    await event_agents.dispatch_rows([_breach_rec([tg_ch])])
    assert sent == []


@pytest.mark.asyncio
async def test_mixed_log_and_telegram_record_on_non_main_branch_only_logs(monkeypatch):
    """The actual bug scenario: a single shared record carrying BOTH 'log'
    and 'telegram' (e.g. an agent with events: [{"channel": "telegram"},
    {"channel": "log"}] and no custom per-channel message, which group
    into ONE record per events.py's message-grouping). On a non-main
    branch, 'log' must still fire while 'telegram' stays dark — in the
    SAME dispatch call, not just in two separately-tested pure cases."""
    import backend.shared.helpers.utils as u
    import backend.shared.helpers.alert_utils as au
    captured, sent = [], []
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    monkeypatch.setattr(u, "config", {"deploy_branch": "dev"})
    # `_send_log_channel` (the 'log' channel sender) was relocated to
    # grammar_tokens/channel_log.py (Wave 1, DSL-token-unification plan,
    # Part B — channels); it reads its OWN module-level `_EVENTS_LOGGER`
    # (same real singleton object, but a separate attribute reference
    # for monkeypatch purposes), not `event_agents`'s.
    monkeypatch.setattr(
        _channel_log_mod, "_EVENTS_LOGGER",
        SimpleNamespace(warning=lambda msg, **k: captured.append(msg)),
    )
    monkeypatch.setattr(au, "_send_telegram", lambda msg, **k: sent.append(msg))

    async def load():
        return [_breach_agent()]

    monkeypatch.setattr(event_agents, "load_agents", load)
    mixed = [{"channel": "telegram", "enabled": True, "gate": True}, _log_ch()]
    await event_agents.dispatch_rows([_breach_rec(mixed)])
    assert len(captured) == 1
    assert sent == []


@pytest.mark.asyncio
async def test_log_only_record_fires_during_sim_regardless_of_notify_setting(monkeypatch):
    import backend.shared.helpers.utils as u
    captured = []
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
    monkeypatch.setattr(event_agents, "_sim_notify_allowed", lambda: False)
    # `_send_log_channel` (the 'log' channel sender) was relocated to
    # grammar_tokens/channel_log.py (Wave 1, DSL-token-unification plan,
    # Part B — channels); it reads its OWN module-level `_EVENTS_LOGGER`
    # (same real singleton object, but a separate attribute reference
    # for monkeypatch purposes), not `event_agents`'s.
    monkeypatch.setattr(
        _channel_log_mod, "_EVENTS_LOGGER",
        SimpleNamespace(warning=lambda msg, **k: captured.append(msg)),
    )

    async def load():
        return [_breach_agent()]

    monkeypatch.setattr(event_agents, "load_agents", load)
    await event_agents.dispatch_rows([_breach_rec([_log_ch(sim_mode=True)], sim_mode=True)])
    assert len(captured) == 1


@pytest.mark.asyncio
async def test_real_channels_respect_sim_notify_setting_regression_guard(monkeypatch):
    """Regression guard — the existing sim-notify gate must still
    correctly block real notification channels during an un-switched-on
    simulator run; only 'log' is exempt."""
    import backend.shared.helpers.utils as u
    import backend.shared.helpers.alert_utils as au
    sent = []
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
    monkeypatch.setattr(event_agents, "_sim_notify_allowed", lambda: False)
    monkeypatch.setattr(au, "_send_telegram", lambda msg, **k: sent.append(msg))

    async def load():
        return [_breach_agent()]

    monkeypatch.setattr(event_agents, "load_agents", load)
    tg_ch = {"channel": "telegram", "enabled": True, "gate": True}
    await event_agents.dispatch_rows([_breach_rec([tg_ch], sim_mode=True)])
    assert sent == []


@pytest.mark.asyncio
async def test_mixed_log_and_telegram_record_during_sim_only_logs(monkeypatch):
    """Sim-mode sibling of the branch-gate mixed-record bug fix: 'log' and
    'telegram' sharing one record during an un-switched-on simulator run —
    'log' fires, 'telegram' doesn't, in the same dispatch call."""
    import backend.shared.helpers.utils as u
    import backend.shared.helpers.alert_utils as au
    captured, sent = [], []
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
    monkeypatch.setattr(event_agents, "_sim_notify_allowed", lambda: False)
    # `_send_log_channel` (the 'log' channel sender) was relocated to
    # grammar_tokens/channel_log.py (Wave 1, DSL-token-unification plan,
    # Part B — channels); it reads its OWN module-level `_EVENTS_LOGGER`
    # (same real singleton object, but a separate attribute reference
    # for monkeypatch purposes), not `event_agents`'s.
    monkeypatch.setattr(
        _channel_log_mod, "_EVENTS_LOGGER",
        SimpleNamespace(warning=lambda msg, **k: captured.append(msg)),
    )
    monkeypatch.setattr(au, "_send_telegram", lambda msg, **k: sent.append(msg))

    async def load():
        return [_breach_agent()]

    monkeypatch.setattr(event_agents, "load_agents", load)
    mixed = [{"channel": "telegram", "enabled": True, "gate": True}, _log_ch(sim_mode=True)]
    await event_agents.dispatch_rows([_breach_rec(mixed, sim_mode=True)])
    assert len(captured) == 1
    assert sent == []


@pytest.mark.asyncio
async def test_breach_record_sends_only_its_stored_channels(monkeypatch):
    import backend.shared.helpers.utils as u
    import backend.shared.helpers.alert_utils as au
    import backend.shared.helpers.mail_utils as mu
    sent = {"tg": [], "ntfy": [], "mail": []}
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    monkeypatch.setattr(au, "get_alert_recipients", lambda: ["a@x.com"])
    monkeypatch.setattr(mu, "send_email", lambda *a, **k: sent["mail"].append(a))
    monkeypatch.setattr(au, "_send_telegram", lambda msg, **k: sent["tg"].append(msg))
    monkeypatch.setattr(au, "send_ntfy_alert", lambda title, message, priority=None: sent["ntfy"].append((title, message, priority)))
    channels = [{"channel": "telegram", "enabled": True, "gate": True},
                {"channel": "ntfy", "enabled": True, "priority": "urgent", "gate": True},
                {"channel": "email", "enabled": True, "gate": True}]
    spec = event_agents.BREACH_AGENT
    agent = SimpleNamespace(slug=spec["slug"], **{k: spec[k] for k in ("conditions", "events", "actions")})
    await event_agents.dispatch([_breach_rec(channels)], [agent])
    # 2026-10-31 — trailing tag: action agent = the real breaching
    # agent's name ("Account funds gone negative" -> tag_token'd),
    # alert agent = BREACH_AGENT's own slug ("cycle-breach-alert" ->
    # tag_token'd) — `alert_event="breach"` has no `ALERT_EVENT_DISPATCH`
    # entry (that table only covers the 16 collapsed post-2026-10-25
    # detector specs), so the fallback to `agent.slug` applies here.
    # 2026-11-06 — 4th slot is the record's own level ("info").
    _tag = "\n#account_funds_gone_negative #via_cycle_breach_alert #info"
    assert sent["tg"] == [f"Alert — Account funds gone negative{_tag}"]
    assert sent["ntfy"] == [(
        "Account funds gone negative",
        f"Alert — Account funds gone negative\nCondition: cash < 0{_tag}",
        "urgent",
    )]
    assert sent["mail"][0][1] == "a@x.com" and sent["mail"][0][2] == "RamboQuant Agent: Account funds gone negative"
    assert sent["mail"][0][0] == "RamboQuant"


@pytest.mark.asyncio
async def test_breach_record_respects_disabled_capability(monkeypatch):
    import backend.shared.helpers.utils as u
    import backend.shared.helpers.alert_utils as au
    sent = []
    monkeypatch.setattr(u, "is_enabled", lambda cap: False)
    monkeypatch.setattr(au, "_send_telegram", lambda msg, **k: sent.append(msg))
    spec = event_agents.BREACH_AGENT
    agent = SimpleNamespace(slug=spec["slug"], **{k: spec[k] for k in ("conditions", "events", "actions")})
    await event_agents.dispatch([_breach_rec([{"channel": "telegram", "enabled": True, "gate": True}])], [agent])
    assert sent == []


def test_telegram_ntfy_email_and_log_are_recorded_channels():
    """Sprint 6 moved 'log' off events.py's direct-dispatch branches onto
    this same recorded-channel path. websocket/inapp are an explicit,
    operator-confirmed exclusion — they stay UI broadcasts, dispatched
    directly inside events.py:_dispatch_channel, and must never join
    _RECORDED_CHANNELS."""
    from backend.api.algo import events
    assert events._RECORDED_CHANNELS == {"telegram", "email", "ntfy", "log"}
    assert "websocket" not in events._RECORDED_CHANNELS
    assert "inapp" not in events._RECORDED_CHANNELS
    assert event_agents.CHANNELS["email"][0] == "mail"


@pytest.mark.asyncio
async def test_log_channel_entry_logs_via_logger_warning(monkeypatch):
    """event_agents.py's new 'log' CHANNELS entry writes a logger.warning
    line — the self-contained plain-log send ported from events.py's old
    `_log_channel` now that 'log' renders through this table instead of
    events.py's direct-dispatch branches."""
    import backend.shared.helpers.utils as u
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    captured = []
    # See the comment above the other `_EVENTS_LOGGER` patches in this
    # file — `_send_log_channel` reads grammar_tokens/channel_log.py's
    # own module-level `_EVENTS_LOGGER`, not `event_agents`'s.
    monkeypatch.setattr(
        _channel_log_mod, "_EVENTS_LOGGER",
        SimpleNamespace(warning=lambda msg, **k: captured.append((msg, k.get("extra")))),
    )
    ch = {"channel": "log", "enabled": True, "gate": True,
          "log_line": "ALERT [loss-funds]: Account funds gone negative — cash < 0",
          "log_agent_slug": "loss-funds", "log_sim_mode": False}
    out = ("Account funds gone negative", "Alert — body text", "Alert — body text")
    agent = SimpleNamespace(slug="loss-funds", tier="critical")

    sent = await event_agents._send_channel(ch, out, agent)

    assert sent is True
    assert len(captured) == 1
    msg, extra = captured[0]
    assert msg == "ALERT [loss-funds]: Account funds gone negative — cash < 0"
    assert extra == {"tags": ["agent"], "agent_slug": "loss-funds", "sim_mode": False}
    assert "alert_event" not in extra, (
        "must never carry alert_event — would re-match BREACH_AGENT's own "
        "condition on the next log flush and loop forever"
    )


@pytest.mark.asyncio
async def test_log_channel_falls_back_to_title_and_body_without_prebuilt_line(monkeypatch):
    """A caller that doesn't pre-build log_line/log_agent_slug (e.g. a
    future renderer, or a producer supplying its own per-record dynamic
    `channels` override like `MARKET_STATUS_ALERT_AGENT` — see
    `action_send_market_status.py`'s plain `{"channel": "log", "enabled":
    True}` literal) still gets a sane 'title — body' log line instead of
    crashing.

    2026-11-05 live fix (operator report: a false "unrouted alertable
    record" self-alert for market_status) — `agent_slug` must fall back
    to the real firing `agent.slug` here, NOT stay `None`. Before this
    fix, a `None` `agent_slug` made `_looks_alert_shaped()`'s own
    echo-exclusion (`if extra.get("agent_slug") and not
    extra.get("alert_event")`) treat the record as a FRESH alert-shaped
    observation instead of recognising it as this channel's own delivery
    echo — confirmed live: this exact record (tags=["warning","agent"],
    alert_event=None) was wrongly flagged unrouted and self-alerted."""
    import backend.shared.helpers.utils as u
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    captured = []
    # See the comment above the other `_EVENTS_LOGGER` patches in this
    # file — `_send_log_channel` reads grammar_tokens/channel_log.py's
    # own module-level `_EVENTS_LOGGER`, not `event_agents`'s.
    monkeypatch.setattr(
        _channel_log_mod, "_EVENTS_LOGGER",
        SimpleNamespace(warning=lambda msg, **k: captured.append((msg, k.get("extra")))),
    )
    ch = {"channel": "log", "enabled": True}
    out = ("Some Title", "Some Body")
    agent = SimpleNamespace(slug="x", tier="low")

    sent = await event_agents._send_channel(ch, out, agent)

    assert sent is True
    assert captured[0][0] == "Some Title — Some Body"
    assert captured[0][1] == {"tags": ["agent"], "agent_slug": "x", "sim_mode": False}


@pytest.mark.asyncio
async def test_log_channel_echo_is_never_flagged_as_unrouted_end_to_end(monkeypatch):
    """End-to-end regression guard for the live bug: a 'log' channel
    delivery with no pre-baked `log_agent_slug` (the per-record dynamic-
    channels shape) must produce a `LogEvent`-style record that
    `_looks_alert_shaped()` correctly excludes as an echo — never a
    fresh unrouted observation."""
    import backend.shared.helpers.utils as u
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    captured = []
    monkeypatch.setattr(
        _channel_log_mod, "_EVENTS_LOGGER",
        SimpleNamespace(warning=lambda msg, **k: captured.append((msg, k.get("extra")))),
    )
    ch = {"channel": "log", "enabled": True}
    out = ("Market Status", "Market Status — 2026-11-05 ...")
    agent = SimpleNamespace(slug="market-status-alert", tier="info")

    sent = await event_agents._send_channel(ch, out, agent)
    assert sent is True

    msg, extra = captured[0]
    fake_rec = {"level": "WARNING", "tags": ["warning", "agent"], "extra": extra, "message": msg}
    assert event_agents._looks_alert_shaped(fake_rec) is False


@pytest.mark.asyncio
async def test_dispatch_rows_restores_bulk_bodies_for_sending(monkeypatch):
    from backend.shared.helpers import utils as u
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
    seen = []

    async def load():
        return [SimpleNamespace(slug="x")]

    async def capture(records, agents):
        seen.extend(records)
        return 0

    monkeypatch.setattr(event_agents, "load_agents", load)
    monkeypatch.setattr(event_agents, "dispatch", capture)
    rec = _rec()
    rec["extra"]["alert_event"] = "summary"
    rec["_bulk"] = {"tg_table": "BIG"}
    await event_agents.dispatch_rows([rec])
    assert seen[0]["extra"]["tg_table"] == "BIG"


def test_email_recipients_default_to_alert_list(monkeypatch):
    import backend.shared.helpers.alert_utils as au
    monkeypatch.setattr(au, "get_alert_recipients", lambda: ["ops@x.com"])
    assert event_agents.resolve_email_recipients(None) == ["ops@x.com"]
    assert event_agents.resolve_email_recipients("alert") == ["ops@x.com"]


def test_email_recipients_explicit_list_drops_non_addresses():
    assert event_agents.resolve_email_recipients(["a@x.com", "nope", "b@y.com"]) == ["a@x.com", "b@y.com"]
    assert event_agents.resolve_email_recipients("partners") == []


def test_email_channel_sends_only_to_its_configured_recipients(monkeypatch):
    import backend.shared.helpers.mail_utils as mu
    sent = []
    monkeypatch.setattr(mu, "send_email", lambda name, addr, subj, body: sent.append(addr))
    event_agents._send_email_channel("t", "b", None, email=("s", "<html/>"), recipients=["only@x.com"])
    assert sent == ["only@x.com"]


# test_gtt_acceptance_accepts_active_and_rejects_refused /
# test_gtt_acceptance_reports_a_failed_read removed (Bracket/
# Template-GTT removal, T3.1, 2026-11) — _verify_gtt_accepted lived in
# backend.api.algo.template_attach, deleted.


def test_gtt_not_accepted_agent_is_seeded_and_renders():
    """2026-10-25 alert-channel collapse: GTT_NOT_ACCEPTED_AGENT's own
    dict is retired from SEEDED_AGENTS (no longer a standalone Agent
    row), but its render/channel contract survives verbatim inside
    ALERT_EVENT_DISPATCH, keyed by its own alert_event."""
    from backend.api.algo import event_agents as ea
    assert ea.GTT_NOT_ACCEPTED_AGENT not in ea.SEEDED_AGENTS
    assert ea.validate_seed_spec(ea.GTT_NOT_ACCEPTED_AGENT) == []
    entry = ea.ALERT_EVENT_DISPATCH["gtt_not_accepted"]
    assert entry["render"] == "gtt_not_accepted"
    assert entry["source_slug"] == "gtt-not-accepted-alert"


# ═══════════════════════════════════════════════════════════════════════════
#  PLAN Part 1 — generalize the token-driven priority resolver (item 1),
#  collapse the 5 generic_notice agents onto a shared table (item 2), fix
#  SEED_VERSION silently overwriting an operator edit (item 3), per-record
#  dispatch trace (item 4), and the fail-loud unrouted-record catch-all
#  (item 5). See .claude/PLAN.md Part 1 / docs/specs/ALERT_AGENTS_DESIGN.md.
# ═══════════════════════════════════════════════════════════════════════════

# ── Item 1 — generalized token-driven priority resolver ──────────────────

@pytest.mark.asyncio
async def test_generalized_priority_resolver_applies_to_any_agent_not_just_rich_alert(monkeypatch):
    """`_rec_tracked_ntfy_priority`/`_channel_with_tracked_priority` are
    not special-cased to RICH_ALERT_AGENT — ANY agent whose own ntfy
    channel carries no hardcoded `priority` resolves it from the
    record's own explicit `priority` token (the `log(priority=...)` DSL
    param — see `actions.py:emit_log`)."""
    from backend.api.algo import event_agents
    sent = []
    monkeypatch.setitem(event_agents.CHANNELS, "ntfy",
                        ("ntfy", lambda t, b, tg=None, priority=None: sent.append(priority)))
    monkeypatch.setattr(event_agents, "_channel_enabled", lambda cap: True)
    agent = _agent(events=[{"channel": "ntfy", "enabled": True}])  # no hardcoded priority
    rec = _rec(priority="low")
    await event_agents.dispatch([rec], [agent])
    assert sent == ["low"]


@pytest.mark.asyncio
async def test_generalized_priority_resolver_falls_back_to_tier_when_no_explicit_token(monkeypatch):
    """No explicit `priority` token -> falls back to the agent's own
    `tier`-derived default, same as RICH_ALERT_AGENT's existing path —
    zero-regression fallback chain for an agent that opts in to the
    generalized resolver by omitting a hardcoded priority."""
    from backend.api.algo import event_agents
    from backend.shared.helpers.alert_utils import _TIER_TO_NTFY_PRIORITY
    sent = []
    monkeypatch.setitem(event_agents.CHANNELS, "ntfy",
                        ("ntfy", lambda t, b, tg=None, priority=None: sent.append(priority)))
    monkeypatch.setattr(event_agents, "_channel_enabled", lambda cap: True)
    agent = SimpleNamespace(
        slug="t", tier="high", conditions=event_agents.FILL_AGENT["conditions"],
        events=[{"channel": "ntfy", "enabled": True}], actions=event_agents.FILL_AGENT["actions"],
    )
    rec = _rec()  # no priority, no tier token on the record itself
    await event_agents.dispatch([rec], [agent])
    assert sent == [_TIER_TO_NTFY_PRIORITY["high"]]


@pytest.mark.asyncio
async def test_generalized_priority_resolver_never_overrides_an_explicit_hardcoded_priority(monkeypatch):
    """Explicit per-channel priority always wins over a record's token —
    every currently-hardcoded agent (e.g. CHASE_CANCEL_AGENT's ntfy
    "urgent") is unaffected if it doesn't opt in to the generalized
    resolver."""
    from backend.api.algo import event_agents
    sent = []
    monkeypatch.setitem(event_agents.CHANNELS, "ntfy",
                        ("ntfy", lambda t, b, tg=None, priority=None: sent.append(priority)))
    monkeypatch.setattr(event_agents, "_channel_enabled", lambda cap: True)
    agent = _agent(events=[{"channel": "ntfy", "enabled": True, "priority": "urgent"}])
    rec = _rec(priority="low")
    await event_agents.dispatch([rec], [agent])
    assert sent == ["urgent"]


# ── Item 2 — 5 generic_notice agents sourced from one shared table ───────

def test_generic_notice_agents_sourced_from_shared_table_byte_identical():
    """Each of the 5 agents is still a separately-named dict built from
    `_GENERIC_NOTICE_SPECS` + `_build_generic_notice_agent()` — the
    collapse is to the MECHANISM, not the identity (council item 2 /
    UX review). Pins the exact `conditions`/`actions` content for every
    one, plus the `priority` token each now carries (2026-10
    routing-tree plan — channel selection moved to
    `alert_routing.py`'s per-slug override table; see
    `test_alert_routing_matches_frozen_pre_migration_oracle` for proof
    the RESOLVED channel list for each of these 5 slugs is unchanged)."""
    from backend.api.algo import event_agents as ea
    # 2026-10-25 tag-unification: condition tag is now the additive
    # "alert" token for all 5, not the category tag ("gtt"/"broker"/
    # "visitor") — `where.alert_event` already uniquely discriminates
    # each one. See `ea.SEED_VERSION`'s own comment for the rationale.
    # 2026-10-30 — every `_GENERIC_NOTICE_SPECS` entry now carries a
    # `description` key (operator: "alert agents don't have description")
    # fed through `_build_generic_notice_agent()` via `spec.get(
    # "description", "")`. Only `visitor-report-alert` sets real text —
    # it's the one entry still live in `SEEDED_AGENTS`; the other 4 are
    # retired and keep the "" default (harmless, since they're never
    # seeded).
    assert ea.GTT_ASYMMETRIC_AGENT == {
        "slug": "gtt-asymmetric-alert", "name": "GTT asymmetric",
        "description": "",
        "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                               "where": {"alert_event": "gtt_asymmetric"}}},
        "priority": "high",
        "actions": [{"type": "render", "render": "generic_notice"}],
    }
    assert ea.OCO_DOUBLE_FIRE_AGENT == {
        "slug": "oco-double-fire-alert", "name": "OCO double-fire",
        "description": "",
        "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                               "where": {"alert_event": "oco_double_fire"}}},
        "priority": "urgent",
        "actions": [{"type": "render", "render": "generic_notice"}],
    }
    assert ea.TICKER_RECOVERED_AGENT == {
        "slug": "ticker-recovered-alert", "name": "Ticker recovered",
        "description": "",
        "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                               "where": {"alert_event": "ticker_recovered"}}},
        "priority": "high",
        "actions": [{"type": "render", "render": "generic_notice"}],
    }
    assert ea.TICKER_DEGRADED_AGENT == {
        "slug": "ticker-degraded-alert", "name": "Ticker degraded",
        "description": "",
        "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                               "where": {"alert_event": "ticker_degraded"}}},
        "priority": "urgent",
        "actions": [{"type": "render", "render": "generic_notice"}],
    }
    assert ea.VISITOR_REPORT_AGENT == {
        "slug": "visitor-report-alert", "name": "Visitor report",
        "description": "Sends the periodic site-visitor traffic report.",
        "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                               "where": {"alert_event": "visitor_report"}}},
        "priority": "info",
        "actions": [{"type": "render", "render": "generic_notice"}],
    }


def test_generic_notice_agents_are_every_spec_in_the_shared_table():
    """Every row in `_GENERIC_NOTICE_SPECS` produces a SEEDED_AGENTS
    entry, and no OTHER TABLE-SOURCED `generic_notice` agent exists
    outside the table — guards against a future table-style agent being
    added as a one-off literal instead of a table row.

    `UNROUTED_ALERT_AGENT` (council item 5 fix) and `USER_REGISTERED_AGENT`
    (2026-10 operator-reported registration-alert gap) are DELIBERATE,
    documented exceptions — each is a single standalone agent that
    reuses the shared `generic_notice` renderer (neither needs bespoke
    title/body logic; both build `title`/`body` directly onto the log
    record's own `extra` at the producer) without belonging to the
    tag-shaped table above, so both are excluded from this equality by
    name, not silently allowed to drift the count."""
    from backend.api.algo import event_agents as ea
    built_slugs = {ea._build_generic_notice_agent(spec)["slug"] for spec in ea._GENERIC_NOTICE_SPECS}
    assert built_slugs == {
        "gtt-asymmetric-alert", "oco-double-fire-alert", "ticker-recovered-alert",
        "ticker-degraded-alert", "visitor-report-alert", "app-message-alert",
    }
    # 2026-10-25 alert-channel collapse: 4 of these 5 built specs
    # (gtt_asymmetric/oco_double_fire/ticker_recovered/ticker_degraded)
    # are no longer standalone SEEDED_AGENTS entries — their
    # render/channel contract moved into ALERT_EVENT_DISPATCH instead.
    # VISITOR_REPORT_AGENT is the one deliberate exception that stays a
    # standalone seeded agent (dedicated telegram_info channel). The
    # `USER_REGISTERED_AGENT` exclusion below is now a no-op (it too is
    # collapsed and no longer in SEEDED_AGENTS at all) — kept for
    # documentation continuity with the historical exclusion rule.
    #
    # 2026-11-04 fix — GTT_ORPHAN_CANCELLED_AGENT was a SECOND deliberate
    # standalone `generic_notice` user, outside `_GENERIC_NOTICE_SPECS`
    # entirely (see its own dict comment in event_agents.py for why it
    # was kept standalone rather than folded into the heavily-pinned
    # 16/18-entry collapsed table at the time). 2026-11 alert-agent audit
    # fix — DRAFT_SWEEP_AGENT is a THIRD such standalone user, same
    # reasoning (and the one still genuinely standalone, see below).
    # 2026-11-08 audit fix (item 9) — APP_MESSAGE_AGENT was built from
    # `_GENERIC_NOTICE_SPECS` too (unlike the other three, which are
    # standalone literals outside the table), so it used to show up here
    # for a different reason: it was a genuinely new, non-collapsed
    # table entry.
    #
    # 2026-11-19 fold — `GTT_ORPHAN_CANCELLED_AGENT` and
    # `APP_MESSAGE_AGENT` both fold into `_COLLAPSED_DETECTOR_SPECS` and
    # are no longer standalone `SEEDED_AGENTS` entries, so neither shows
    # up in this `SEEDED_AGENTS`-only sweep any more (their render
    # contract still exists, verbatim, inside `ALERT_EVENT_DISPATCH` —
    # see `test_alert_channel_collapse.py`'s own parity tests for both).
    # `draft-sweep-alert` could not be folded the same way — its sole
    # channel is `telegram_info`, which the 3 generic channel agents'
    # `only_channel` filter cannot route to — so it remains the one
    # genuinely standalone `generic_notice` user besides `visitor-
    # report-alert`.
    #
    # 2026-11-20 (live ZG0790 CAPTCHA incident) — `broker-login-
    # blocked-alert` deliberately does NOT join this set. It has its
    # own dedicated renderer (`_render_broker_login_blocked`), not
    # `generic_notice` — the real producer
    # (`connections.py:_attempt_login_with_cooloff()`) never sets
    # `extra["body"]`, which `generic_notice` requires; it carries the
    # real Zerodha error text baked into the log MESSAGE itself.
    # Reusing `generic_notice` here was tried and confirmed wrong
    # (empty body, generic "Deploy out of sync" title) before this
    # dedicated renderer was written.
    #
    # 2026-11-26 — `pnl-reconciliation-alert` joins this set, a FOURTH
    # standalone `generic_notice` user. Its producer
    # (`scripts/kite_console_pnl_sync.py:
    # alert_pnl_reconciliation_disagreement()`) sets `extra["title"]`/
    # `extra["body"]` directly, so the generic renderer applies cleanly
    # — same shape as `draft-sweep-alert`.
    standalone_generic_notice_slugs = {
        spec["slug"] for spec in ea.SEEDED_AGENTS
        if any(isinstance(a, dict) and a.get("render") == "generic_notice" for a in spec.get("actions") or [])
    } - {ea.UNROUTED_ALERT_AGENT["slug"], ea.USER_REGISTERED_AGENT["slug"]}
    assert standalone_generic_notice_slugs == {
        "visitor-report-alert", "draft-sweep-alert", "pnl-reconciliation-alert",
    }
    for alert_event, source_slug in [
        ("gtt_asymmetric", "gtt-asymmetric-alert"), ("oco_double_fire", "oco-double-fire-alert"),
        ("ticker_recovered", "ticker-recovered-alert"), ("ticker_degraded", "ticker-degraded-alert"),
    ]:
        entry = ea.ALERT_EVENT_DISPATCH[alert_event]
        assert entry["render"] == "generic_notice"
        assert entry["source_slug"] == source_slug


@pytest.mark.asyncio
async def test_draft_sweep_agent_is_seeded_and_dispatches_to_telegram_info_only(monkeypatch):
    """2026-11 alert-agent audit fix — `background.py:_ds_tick_draft_
    sweep()` used to call `alert_utils._send_telegram_info()` directly,
    bypassing this file's log-then-dispatch pipeline entirely. Standalone
    `DRAFT_SWEEP_AGENT` (a THIRD deliberate standalone `generic_notice`
    user outside `_GENERIC_NOTICE_SPECS`, same shape as
    `GTT_ORPHAN_CANCELLED_AGENT`/`VISITOR_REPORT_AGENT`) now matches its
    producer's tagged log record and delivers it on the dedicated
    `telegram_info` channel only — matching the old direct call's own
    channel exactly, via `alert_routing._PER_SLUG_OVERRIDES
    ['draft-sweep-alert']` — never `telegram`/`ntfy`."""
    import backend.shared.helpers.utils as u
    from backend.api.algo import event_agents as ea

    assert ea.DRAFT_SWEEP_AGENT in ea.SEEDED_AGENTS
    assert ea.validate_seed_spec(ea.DRAFT_SWEEP_AGENT) == []

    sent = {"info": [], "tg": [], "ntfy": []}
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    monkeypatch.setattr(ea, "_channel_enabled", lambda cap: True)
    monkeypatch.setitem(ea.CHANNELS, "telegram_info",
                        ("telegram_info", lambda t, b, tg=None, **k: sent["info"].append((t, b))))
    monkeypatch.setitem(ea.CHANNELS, "telegram",
                        ("telegram", lambda t, b, tg=None, **k: sent["tg"].append((t, b))))
    monkeypatch.setitem(ea.CHANNELS, "ntfy",
                        ("ntfy", lambda t, b, tg=None, priority=None, **k: sent["ntfy"].append((t, b))))

    rec = {"ts": datetime(2026, 11, 11, 2, 30, 0, tzinfo=timezone.utc), "level": "INFO",
           "tags": ["orders", "alert"],
           "extra": {"tags": ["orders", "alert"], "alert_event": "draft_sweep",
                     "title": "Drafts cleared",
                     "body": "3 draft(s) cleared at market open (created before today's session).",
                     "source_type": "process", "source_name": "Draft sweep"}}
    spec = ea.DRAFT_SWEEP_AGENT
    agent = SimpleNamespace(slug=spec["slug"], **{k: spec.get(k, []) for k in ("conditions", "events", "actions")})
    await ea.dispatch([rec], [agent])

    assert len(sent["info"]) == 1
    assert sent["tg"] == []
    assert sent["ntfy"] == []
    title, body = sent["info"][0]
    assert title == "Drafts cleared"
    assert "Source: Draft sweep" in body
    assert "3 draft(s) cleared" in body


@pytest.mark.asyncio
async def test_pnl_reconciliation_agent_is_seeded_and_dispatches_to_telegram_info_only(monkeypatch):
    """2026-11-26 Part 3 — `scripts/kite_console_pnl_sync.py` logs a
    tagged `pnl_reconciliation_disagreement` record rather than sending
    directly. Standalone `PNL_RECONCILIATION_AGENT` matches its
    producer's tagged log record and delivers it on the dedicated
    `telegram_info` channel only, via `alert_routing._PER_SLUG_OVERRIDES
    ['pnl-reconciliation-alert']` — never `telegram`/`ntfy`."""
    import backend.shared.helpers.utils as u
    from backend.api.algo import event_agents as ea

    assert ea.PNL_RECONCILIATION_AGENT in ea.SEEDED_AGENTS
    assert ea.validate_seed_spec(ea.PNL_RECONCILIATION_AGENT) == []

    sent = {"info": [], "tg": [], "ntfy": []}
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    monkeypatch.setattr(ea, "_channel_enabled", lambda cap: True)
    monkeypatch.setitem(ea.CHANNELS, "telegram_info",
                        ("telegram_info", lambda t, b, tg=None, **k: sent["info"].append((t, b))))
    monkeypatch.setitem(ea.CHANNELS, "telegram",
                        ("telegram", lambda t, b, tg=None, **k: sent["tg"].append((t, b))))
    monkeypatch.setitem(ea.CHANNELS, "ntfy",
                        ("ntfy", lambda t, b, tg=None, priority=None, **k: sent["ntfy"].append((t, b))))

    rec = {"ts": datetime(2026, 11, 26, 2, 30, 0, tzinfo=timezone.utc), "level": "WARNING",
           "tags": ["alert"],
           "extra": {"tags": ["alert"], "alert_event": "pnl_reconciliation_disagreement",
                     "title": "Kite Console P&L reconciliation — 1 group(s) disagree",
                     "body": "Z1#### GOLDM (2026-12-31): ground truth 367,000.00 "
                              "vs daily_book -444,000.00 (delta 811,000.00)",
                     "source_type": "process", "source_name": "Kite Console P&L sync"}}
    spec = ea.PNL_RECONCILIATION_AGENT
    agent = SimpleNamespace(slug=spec["slug"], **{k: spec.get(k, []) for k in ("conditions", "events", "actions")})
    await ea.dispatch([rec], [agent])

    assert len(sent["info"]) == 1
    assert sent["tg"] == []
    assert sent["ntfy"] == []
    title, body = sent["info"][0]
    assert title == "Kite Console P&L reconciliation — 1 group(s) disagree"
    assert "Source: Kite Console P&L sync" in body
    assert "GOLDM" in body


# ── Item 3 — SEED_VERSION no longer silently overwrites an operator edit ──

def test_seed_action_updates_when_row_matches_its_last_seed_write():
    """No operator edit happened — the row's current content still
    hashes to what seeding last wrote — so a version bump proceeds to
    update, same as before this fix for an unmodified row."""
    from backend.api.algo.event_agents import seed_action, compute_seed_spec_hash
    cond, ev, act = {"log": {"tag": "gtt"}}, [{"channel": "ntfy"}], []
    row = SimpleNamespace(seed_version=0, seed_spec_hash=compute_seed_spec_hash(cond, ev, act),
                          conditions=cond, events=ev, actions=act)
    assert seed_action(row, current_version=1) == "update"


def test_seed_action_skips_overwrite_of_an_operator_modified_row():
    """The row's CURRENT events no longer match what seeding last wrote
    (`seed_spec_hash`) — an operator edited it via the UI since. A
    version bump must not silently discard that edit."""
    from backend.api.algo.event_agents import seed_action, compute_seed_spec_hash
    cond, act = {"log": {"tag": "gtt"}}, []
    original_hash = compute_seed_spec_hash(cond, [{"channel": "ntfy"}], act)
    row = SimpleNamespace(seed_version=0, seed_spec_hash=original_hash,
                          conditions=cond, events=[{"channel": "telegram"}], actions=act)
    assert seed_action(row, current_version=1) == "modified_skip"


def test_seed_action_still_updates_a_legacy_row_with_no_hash_history():
    """A row that predates `seed_spec_hash` (or was never seeded) has no
    write history to compare against — falls through to 'update',
    identical to this function's pre-fix behavior for legacy data."""
    from backend.api.algo.event_agents import seed_action
    row = SimpleNamespace(seed_version=0, conditions={}, events=[], actions=[])
    assert seed_action(row, current_version=1) == "update"
    assert not hasattr(row, "seed_spec_hash")


def test_compute_seed_spec_hash_is_deterministic_and_key_order_independent():
    from backend.api.algo.event_agents import compute_seed_spec_hash
    a = compute_seed_spec_hash({"b": 1, "a": 2}, [{"channel": "ntfy"}], [])
    b = compute_seed_spec_hash({"a": 2, "b": 1}, [{"channel": "ntfy"}], [])
    assert a == b
    assert a == compute_seed_spec_hash({"a": 2, "b": 1}, [{"channel": "ntfy"}], [])
    assert a != compute_seed_spec_hash({"a": 3, "b": 1}, [{"channel": "ntfy"}], [])


@pytest.mark.asyncio
async def test_seed_event_agents_preserves_operator_edit_and_logs_skip(monkeypatch, capsys):
    """End-to-end through `seed_event_agents()` itself: an operator-edited
    row (current content diverges from its stored seed hash) is NOT
    overwritten when the code's `SEED_VERSION` is bumped, and the skip
    is reported — but `seed_version` IS bumped so this isn't re-reported
    on every restart at the same code version."""
    from backend.api.algo import event_agents as ea

    spec = ea.FILL_AGENT
    original_hash = ea.compute_seed_spec_hash(spec["conditions"], spec.get("events", []), spec["actions"])
    edited_events = [{"channel": "email", "enabled": True}]  # operator's edit via the UI
    row = SimpleNamespace(
        slug=spec["slug"], name=spec["name"], status="active", kind="event",
        seed_version=0, seed_spec_hash=original_hash,
        conditions=spec["conditions"], events=edited_events, actions=spec["actions"],
    )

    class _FakeScalars:
        def all(self):
            return []

    class _FakeResult:
        def scalar_one_or_none(self):
            return row

        def scalars(self):
            # 2026-10-25 alert-channel collapse: `seed_event_agents()`
            # now also runs `_retire_collapsed_event_agents()`, a second
            # query (`Agent.slug.in_(_RETIRED_SLUGS)`) via
            # `.scalars().all()` — unrelated to this test's own
            # single-row fixture, so an empty result here is correct.
            return _FakeScalars()

    class _FakeSession:
        def __init__(self):
            self.committed = False

        async def execute(self, *_a, **_k):
            return _FakeResult()

        async def commit(self):
            self.committed = True

        def add(self, *_a, **_k):
            raise AssertionError("insert must not be attempted for an existing row")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    def _session_factory():
        return _FakeSession()

    monkeypatch.setattr(ea, "SEEDED_AGENTS", (spec,))
    import backend.api.database as db
    monkeypatch.setattr(db, "async_session", _session_factory)
    await ea.seed_event_agents()
    assert row.events == edited_events, "operator's edit must survive the seed pass"
    assert row.seed_version == ea.SEED_VERSION, "seed_version still advances so the skip isn't re-reported forever"
    assert row.seed_spec_hash == original_hash, "hash stays at the ORIGINAL write so a future bump re-detects the same edit"
    assert "operator-modified" in capsys.readouterr().err


# ── 2026-10 routing-tree plan — `priority` threaded through seeding ──────

@pytest.mark.asyncio
async def test_seed_event_agents_insert_writes_priority(monkeypatch):
    """A brand-new row (no existing match -> 'insert') is constructed
    with the spec's own `priority` field, the new `Agent.priority`
    column — same seed pass that writes `conditions`/`events`/`actions`.
    `events` must also be written as `[]` (via `spec.get("events", [])`,
    NOT a literal `spec["events"]` KeyError) for a migrated agent whose
    dict no longer carries that key at all."""
    from backend.api.algo import event_agents as ea

    spec = ea.FILL_AGENT
    assert "events" not in spec, "fixture sanity: FILL_AGENT must be post-migration (no 'events' key)"
    assert spec.get("priority"), "fixture sanity: FILL_AGENT must carry a real priority token"
    added = []

    class _FakeScalars:
        def all(self):
            return []

    class _FakeResult:
        def scalar_one_or_none(self):
            return None  # no existing row -> action == "insert"

        def scalars(self):
            # 2026-10-25 alert-channel collapse — see the sibling fixture
            # above for why `_retire_collapsed_event_agents()`'s own
            # query needs this.
            return _FakeScalars()

    class _FakeSession:
        async def execute(self, *_a, **_k):
            return _FakeResult()

        async def commit(self):
            pass

        def add(self, obj):
            added.append(obj)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(ea, "SEEDED_AGENTS", (spec,))
    import backend.api.database as db
    monkeypatch.setattr(db, "async_session", lambda: _FakeSession())
    await ea.seed_event_agents()
    # Real `Agent(...)` ORM constructor (not mocked — mocking it breaks
    # SQLAlchemy's lambda-SQL analysis of `select(Agent).where(...)` a
    # few lines earlier in `seed_event_agents`, since that analysis
    # inspects `Agent.slug` as a real mapped class attribute). Just
    # constructing an instance does no DB I/O; `_FakeSession.add` is a
    # no-op capture, so nothing is actually persisted.
    assert len(added) == 1
    row = added[0]
    assert row.priority == spec["priority"]
    assert row.events == []
    assert row.conditions == spec["conditions"]
    assert row.actions == spec["actions"]


# ── Item 4 — per-record dispatch trace ────────────────────────────────────

class _FakeTraceLogger:
    def __init__(self):
        self.debug_calls: list[str] = []
        self.warning_calls: list[str] = []

    def isEnabledFor(self, _level):
        return True

    def debug(self, msg, *args):
        self.debug_calls.append(msg % args if args else msg)

    def warning(self, msg, *args):
        self.warning_calls.append(msg % args if args else msg)


@pytest.mark.asyncio
async def test_dispatch_trace_logs_sent_decision_per_channel(monkeypatch, senders):
    """One DEBUG trace line per channel: matched agent slug/tag ->
    resolved channel/priority -> final decision. Does not change what
    actually gets sent (senders fixture still records the real sends)."""
    from backend.api.algo import event_agents
    fake = _FakeTraceLogger()
    monkeypatch.setattr(event_agents, "_logger", fake)
    agent = _agent(events=_TG_NTFY_EVENTS)
    await event_agents.dispatch([_rec()], [agent])
    assert any("channel=telegram" in c and "decision=sent" in c for c in fake.debug_calls)
    assert any("channel=ntfy" in c and "decision=sent" in c for c in fake.debug_calls)
    assert any("agent=t" in c for c in fake.debug_calls)


@pytest.mark.asyncio
async def test_dispatch_trace_logs_action_required_gate_override(monkeypatch):
    """The hidden second gate (`_apply_action_required_ntfy_gate`) is
    exactly the kind of "what's configured != what fired" divergence
    the UX review flagged — the trace must show it was applied."""
    from backend.api.algo import event_agents
    import backend.shared.helpers.utils as u
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    fake = _FakeTraceLogger()
    monkeypatch.setattr(event_agents, "_logger", fake)
    agent = _agent(events=[{"channel": "ntfy", "enabled": True}])
    rec = _rec(action_required=False)  # pure-FYI -> ntfy gate suppresses it entirely
    sent = await event_agents.dispatch([rec], [agent])
    assert sent == 0
    assert any("suppressed_action_required_gate" in c for c in fake.debug_calls)


@pytest.mark.asyncio
async def test_dispatch_trace_logs_log_only_suppression(monkeypatch):
    """A `_log_only` record (branch/sim gate) suppressing a non-'log'
    channel is also traced."""
    from backend.api.algo import event_agents
    fake = _FakeTraceLogger()
    monkeypatch.setattr(event_agents, "_logger", fake)
    agent = _agent(events=[{"channel": "telegram", "enabled": True}])
    rec = _rec()
    rec["_log_only"] = True
    sent = await event_agents.dispatch([rec], [agent])
    assert sent == 0
    assert any("suppressed_log_only" in c for c in fake.debug_calls)


# ── Item 5 — fail-loud catch-all for an unrouted alert-shaped record ─────
#
# 2026-10 fix: the first version of this catch-all logged its self-alert
# via `_logger` (this module's own `log_store.py`-skip-listed logger),
# which is "recursion-safe" only because it can NEVER be captured by
# `LogStoreHandler`/`dispatch_rows()` at all — which also means it could
# NEVER reach a real channel (Telegram/ntfy/email), only stderr. That's
# exactly the silent-failure mode this item exists to prevent. Fixed:
# the self-alert now logs through `_EVENTS_LOGGER` (captured normally)
# tagged with the reserved `alert_event="unrouted_alert"`, which
# `UNROUTED_ALERT_AGENT` matches and actually sends. Recursion safety is
# now an explicit exclusion in `_looks_alert_shaped()` for that exact
# `alert_event`, tested directly below (not inferred from a logger-name
# side effect).

def _capture_real_channels(monkeypatch):
    """Patch telegram + ntfy to capture real sends, same pattern every
    other golden/dispatch test in this suite uses."""
    import backend.shared.helpers.utils as u
    sent = {"tg": [], "ntfy": []}
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    monkeypatch.setitem(event_agents.CHANNELS, "telegram",
                        ("telegram", lambda t, b, tg=None, **k: sent["tg"].append((t, b, tg))))
    monkeypatch.setitem(event_agents.CHANNELS, "ntfy",
                        ("ntfy", lambda t, b, tg=None, priority=None: sent["ntfy"].append((t, b, priority))))
    return sent


@pytest.mark.asyncio
async def test_unrouted_alert_shaped_record_reaches_a_real_channel(monkeypatch):
    """Two-stage, faithful to the real pipeline: (1) an unrouted record
    makes `_emit_unrouted_self_alert()` call the REAL `_EVENTS_LOGGER`,
    captured here via a real `logging.Handler` (not a monkeypatched
    stand-in) and converted through the REAL `log_store.row_for()` —
    exactly what `LogStoreHandler` does on the next flush cycle in
    production. (2) that row is fed back through `dispatch_rows()` with
    `UNROUTED_ALERT_AGENT` active, confirming it ACTUALLY reaches a real
    channel — not just a log line. This is the defect the coordinator
    flagged: the prior version of this test only asserted a log call was
    made via a module logger that `log_store.py` structurally excludes
    from capture, which passed even though that call could never reach
    Telegram/ntfy/email in production."""
    import logging
    from backend.api.algo import event_agents as ea
    from backend.shared.helpers import utils as u
    from backend.shared.helpers.log_store import row_for
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})

    captured_records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record):
            captured_records.append(record)

    handler = _Capture()
    ea._EVENTS_LOGGER.addHandler(handler)
    try:
        async def load_no_match():
            # A real agent on a DIFFERENT (still known/valid) tag, so it
            # legitimately does not match the unrouted record below.
            return [SimpleNamespace(slug="x", conditions={"log": {"tag": "orders", "min_level": "INFO"}},
                                    events=[], actions=[])]

        monkeypatch.setattr(ea, "load_agents", load_no_match)
        unrouted_rec = {"ts": datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc), "level": "WARNING",
                       "logger": "backend.api.algo.chase", "message": "boom", "tags": ["chase"], "extra": {}}
        await ea.dispatch_rows([unrouted_rec])
    finally:
        ea._EVENTS_LOGGER.removeHandler(handler)

    assert len(captured_records) == 1, "exactly one self-alert log call for the one unrouted record"
    self_alert_row = row_for(captured_records[0])
    assert self_alert_row["extra"]["alert_event"] == ea._UNROUTED_ALERT_EVENT
    assert "agent" in self_alert_row["tags"]

    sent = _capture_real_channels(monkeypatch)

    async def load_with_unrouted_agent():
        return [SimpleNamespace(slug=ea.UNROUTED_ALERT_AGENT["slug"],
                                **{k: ea.UNROUTED_ALERT_AGENT[k] for k in ("conditions", "events", "actions")})]

    monkeypatch.setattr(ea, "load_agents", load_with_unrouted_agent)
    await ea.dispatch_rows([self_alert_row])
    assert len(sent["tg"]) == 1 and "chase" in sent["tg"][0][2]
    assert len(sent["ntfy"]) == 1 and sent["ntfy"][0][2] == "high"
    assert "unrouted alertable record" in sent["ntfy"][0][1]


@pytest.mark.asyncio
async def test_unrouted_catch_all_self_alert_record_cannot_trigger_a_second_self_alert(monkeypatch):
    """The actual recursion-safety property, tested directly: feeding
    the self-alert's OWN record shape (tag=agent, alert_event=
    unrouted_alert) back through `dispatch_rows()` — simulating it
    having been captured and re-flushed exactly like any other real log
    row — must never produce a second self-alert, REGARDLESS of whether
    any agent happens to match it."""
    from backend.api.algo import event_agents as ea
    from backend.shared.helpers import utils as u
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
    sent = _capture_real_channels(monkeypatch)
    self_alert_calls = []
    monkeypatch.setattr(ea, "_emit_unrouted_self_alert", lambda rec: self_alert_calls.append(rec))

    async def load_no_match():
        return []  # no agent matches -> would be flagged unrouted if not for the guard

    monkeypatch.setattr(ea, "load_agents", load_no_match)
    self_alert_shaped_rec = {
        "ts": datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc), "level": "WARNING",
        "logger": "backend.api.algo.events", "message": "unrouted alertable record: ...",
        "tags": ["warning", "agent"], "extra": {"alert_event": "unrouted_alert"},
    }
    await ea.dispatch_rows([self_alert_shaped_rec])
    assert self_alert_calls == [], "a record carrying the reserved alert_event must never re-trigger the catch-all"


@pytest.mark.asyncio
async def test_matched_alert_shaped_record_does_not_trigger_the_catch_all(monkeypatch):
    """A record matching at least one agent's conditions is routed, not
    unrouted — no self-alert, even if its channels end up suppressed
    downstream (that's a delivery decision, not a routing failure)."""
    from backend.api.algo import event_agents as ea
    from backend.shared.helpers import utils as u
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
    self_alert_calls = []
    monkeypatch.setattr(ea, "_emit_unrouted_self_alert", lambda rec: self_alert_calls.append(rec))

    async def load():
        return [SimpleNamespace(slug="x", conditions={"log": {"tag": "chase", "min_level": "INFO"}},
                                events=[], actions=[])]

    monkeypatch.setattr(ea, "load_agents", load)
    rec = {"ts": datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc), "level": "WARNING",
           "logger": "backend.api.algo.chase", "message": "boom", "tags": ["chase"], "extra": {}}
    await ea.dispatch_rows([rec])
    assert self_alert_calls == []


@pytest.mark.asyncio
async def test_info_level_record_never_triggers_the_catch_all(monkeypatch):
    """Below WARNING is never "alert-shaped" at all, matched or not —
    the catch-all only concerns records that LOOK like they should have
    alerted."""
    from backend.api.algo import event_agents as ea
    from backend.shared.helpers import utils as u
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
    self_alert_calls = []
    monkeypatch.setattr(ea, "_emit_unrouted_self_alert", lambda rec: self_alert_calls.append(rec))
    monkeypatch.setattr(ea, "load_agents", lambda: _async_empty_agents())
    rec = {"ts": datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc), "level": "INFO",
           "logger": "backend.api.algo.chase", "message": "fyi", "tags": ["chase"], "extra": {}}
    await ea.dispatch_rows([rec])
    assert self_alert_calls == []


@pytest.mark.asyncio
async def test_unknown_tag_never_triggers_the_catch_all():
    """A tag outside the known `LOG_TAG_TOKENS` vocabulary is not
    "alert-shaped" by this catch-all's definition — only a record
    carrying a RECOGNISED alert-tag counts."""
    from backend.api.algo import event_agents as ea
    rec = {"level": "WARNING", "tags": ["totally-made-up-tag"], "extra": {}}
    assert ea._looks_alert_shaped(rec) is False


def test_log_channel_delivery_echo_never_triggers_the_catch_all():
    """2026-10-29 live fix: the 'log' notify-channel's own delivery write
    (`_send_log_channel`) stamps `agent_slug` but never `alert_event` —
    before this guard, that echo was WARNING+ and tagged "agent" (a
    known alert tag) with no event-agent condition shaped to match it,
    so EVERY agent firing with "log" in its channel list produced a
    spurious "unrouted alertable record" self-alert on the very next
    flush. Direct unit test of the exclusion, independent of dispatch
    plumbing or agent matching."""
    from backend.api.algo import event_agents as ea
    log_channel_echo = {"level": "WARNING", "tags": ["warning", "agent"],
                        "extra": {"agent_slug": "loss-positions-total", "sim_mode": False}}
    assert ea._looks_alert_shaped(log_channel_echo) is False
    # Sanity: RICH_ALERT_AGENT's and BREACH_AGENT's own producers also
    # stamp agent_slug, but always alongside a real alert_event — those
    # must stay alert-shaped (they're excluded from the catch-all only
    # because they correctly MATCH their own agent downstream, not
    # because of this guard).
    rich_alert_rec = {"level": "WARNING", "tags": ["agent"],
                      "extra": {"agent_slug": "loss-positions-total", "alert_event": "rich_alert"}}
    assert ea._looks_alert_shaped(rich_alert_rec) is True
    breach_rec = {"level": "WARNING", "tags": ["agent"],
                 "extra": {"agent_slug": "loss-positions-total", "alert_event": "breach"}}
    assert ea._looks_alert_shaped(breach_rec) is True


@pytest.mark.asyncio
async def test_log_channel_delivery_echo_does_not_self_alert_through_dispatch_rows(monkeypatch):
    """End-to-end, through the real `dispatch_rows()` entry point: a
    record shaped exactly like `_send_log_channel`'s own write — tagged
    "agent" at WARNING, carrying `agent_slug` with no `alert_event` —
    must not fire `_emit_unrouted_self_alert`, even when zero agents are
    loaded (the condition under which it would otherwise always fire)."""
    from backend.api.algo import event_agents as ea
    from backend.shared.helpers import utils as u
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
    self_alert_calls = []
    monkeypatch.setattr(ea, "_emit_unrouted_self_alert", lambda rec: self_alert_calls.append(rec))
    monkeypatch.setattr(ea, "load_agents", lambda: _async_empty_agents())
    log_channel_echo = {
        "ts": datetime(2026, 10, 29, 9, 0, tzinfo=timezone.utc), "level": "WARNING",
        "logger": "backend.api.algo.events",
        "message": "ALERT [loss-positions-total]: Positions total loss guardrail - "
                    "positions.total pnl_rate_abs=-9199.69 (<= -6000)",
        "tags": ["warning", "agent"],
        "extra": {"agent_slug": "loss-positions-total", "sim_mode": False},
    }
    await ea.dispatch_rows([log_channel_echo])
    assert self_alert_calls == []


# ─────────────────────────────────────────────────────────────────────────
# 2026-11-30 live fix: `orders.py:_chase_snapshot_broker_status_by_id()`'s
# `asyncio.TimeoutError` branch (`logger.warning("chases/active broker
# snapshot timed out after 10s")`) carries no `extra` at all, so
# `log_store.tags_for()`'s fallback stamps the bare logger-name tag
# "orders" — which collides with the real `log_tags.tags` vocabulary
# token "orders", a coincidence of naming, not intent. Confirmed via
# prod `log_events`: every `unrouted_alert` catch-all fire after the
# chase-lock-eviction fix (`98a214572`) shipped is this exact message.
# These tests build the record through the REAL `logging.LogRecord` ->
# `log_store.row_for()`/`tags_for()` pipeline, not a hand-built dict, so
# a regression in the fallback-tag derivation itself would also be
# caught here, not just a change to the new exclusion's own logic.
# ─────────────────────────────────────────────────────────────────────────

def _orders_log_row(message: str, logger_name: str = "backend.api.routes.orders",
                     level: int = 30) -> dict:
    """Build a `log_store.row_for()`-shaped dict from a real
    `logging.LogRecord`, so the fallback tag derivation
    (`log_store.tags_for()`) runs for real rather than being assumed by
    a hand-built `tags` list."""
    import logging
    from backend.shared.helpers import log_store
    record = logging.LogRecord(
        name=logger_name, level=level, pathname=__file__, lineno=1,
        msg=message, args=(), exc_info=None,
    )
    return log_store.row_for(record)


def test_chase_snapshot_timeout_tag_falls_back_to_orders_known_vocabulary():
    """Sanity check pinning the ROOT CAUSE: with no explicit `extra`,
    the real fallback stamps tag "orders", and "orders" really is in
    the known alert-tag vocabulary — i.e. this record would be
    alert-shaped WITHOUT the new exclusion below."""
    row = _orders_log_row("chases/active broker snapshot timed out after 10s")
    assert "orders" in row["tags"]
    from backend.api.algo import event_agents as ea
    assert "orders" in ea._known_alert_tags()


def test_chase_snapshot_timeout_is_not_alert_shaped():
    from backend.api.algo import event_agents as ea
    row = _orders_log_row("chases/active broker snapshot timed out after 10s")
    assert ea._looks_alert_shaped(row) is False


@pytest.mark.asyncio
async def test_chase_snapshot_timeout_never_triggers_the_unrouted_catch_all(monkeypatch):
    """End-to-end through `_run_unrouted_catch_all()` with zero agents
    loaded — the condition under which an alert-shaped record would
    otherwise always self-alert."""
    from backend.api.algo import event_agents as ea
    self_alert_calls = []
    monkeypatch.setattr(ea, "_emit_unrouted_self_alert", lambda rec: self_alert_calls.append(rec))
    row = _orders_log_row("chases/active broker snapshot timed out after 10s")
    ea._run_unrouted_catch_all([row], [])
    assert self_alert_calls == []


def test_a_different_orders_warning_is_still_alert_shaped():
    """Regression guard: the exclusion is message-specific, not a
    blanket exclusion of the `backend.api.routes.orders` module — a
    genuine order-lifecycle WARNING from the same logger must still be
    classified as alert-shaped."""
    from backend.api.algo import event_agents as ea
    row = _orders_log_row("order rejected by broker: insufficient margin")
    assert ea._looks_alert_shaped(row) is True


@pytest.mark.asyncio
async def test_a_different_orders_warning_still_reaches_the_catch_all(monkeypatch):
    from backend.api.algo import event_agents as ea
    self_alert_calls = []
    monkeypatch.setattr(ea, "_emit_unrouted_self_alert", lambda rec: self_alert_calls.append(rec))
    row = _orders_log_row("order rejected by broker: insufficient margin")
    ea._run_unrouted_catch_all([row], [])
    assert len(self_alert_calls) == 1


def test_same_message_text_from_a_different_logger_is_still_alert_shaped():
    """Regression guard: the exclusion is anchored on the producing
    logger too, not message text alone — an identical message string
    logged from a different module must not be swallowed."""
    from backend.api.algo import event_agents as ea
    row = _orders_log_row("chases/active broker snapshot timed out after 10s",
                          logger_name="backend.api.algo.chase")
    assert ea._looks_alert_shaped(row) is True


def test_recursion_guard_is_the_reserved_alert_event_not_logger_exclusion():
    """The real recursion guard is `_looks_alert_shaped()` explicitly
    rejecting the reserved `alert_event` — direct unit test, independent
    of dispatch plumbing or agent matching. This is the property that
    replaces the old (broken) logger-exclusion guard."""
    from backend.api.algo import event_agents as ea
    self_alert_rec = {"level": "WARNING", "tags": ["agent"],
                      "extra": {"alert_event": ea._UNROUTED_ALERT_EVENT}}
    assert ea._looks_alert_shaped(self_alert_rec) is False
    # Sanity: an otherwise-identical record WITHOUT the reserved
    # alert_event IS alert-shaped — the guard is specific to this one
    # value, not a blanket exclusion of the "agent" tag.
    ordinary_rec = {"level": "WARNING", "tags": ["agent"], "extra": {"alert_event": "breach"}}
    assert ea._looks_alert_shaped(ordinary_rec) is True


def test_unrouted_alert_agent_is_seeded_and_uses_the_reserved_event():
    """`UNROUTED_ALERT_AGENT`'s own condition must match exactly the
    shape `_emit_unrouted_self_alert()` builds, or the self-alert can
    log successfully but still never reach a real channel."""
    from backend.api.algo import event_agents as ea
    assert ea.UNROUTED_ALERT_AGENT in ea.SEEDED_AGENTS
    assert ea.validate_seed_spec(ea.UNROUTED_ALERT_AGENT) == []
    leaf = ea.UNROUTED_ALERT_AGENT["conditions"]["log"]
    # 2026-10-25 tag-unification — condition tag is now the additive
    # "alert" token, not the category "agent" tag (the self-alert's own
    # producer still carries "agent" too, additively — see
    # `_emit_unrouted_self_alert`'s own tags list).
    assert leaf["tag"] == "alert"
    assert leaf["where"]["alert_event"] == ea._UNROUTED_ALERT_EVENT == "unrouted_alert"
    assert {c["channel"] for c in ea.UNROUTED_ALERT_AGENT["events"]} >= {"telegram", "ntfy"}


# ─────────────────────────────────────────────────────────────────────────
# 2026-11-05 live fix (operator, screenshot of a real self-alert): the
# trailing agent/alert tag line used to start its own paragraph
# ("\n\n#tag1 #tag2"), and `_emit_unrouted_self_alert`'s own 200-char
# message cap could cut straight through that tag line, rendering a
# dangling "...#market_status #" with nothing after the second '#'.
# Fixed two ways: (1) the tag line is now appended to the SAME line as
# the body ("... #tag1 #tag2", single space, no newline) — operator:
# "the tags should be on the same line"; (2) `_safe_truncate_message`
# drops a trailing dangling '#...' fragment instead of leaving half of
# it visible when a hard length cap does land inside it.
# ─────────────────────────────────────────────────────────────────────────

class TestSafeTruncateMessage:
    def test_short_string_is_returned_unchanged(self):
        from backend.api.algo import event_agents as ea
        assert ea._safe_truncate_message("short", 200) == "short"

    def test_exact_limit_is_returned_unchanged(self):
        from backend.api.algo import event_agents as ea
        s = "x" * 200
        assert ea._safe_truncate_message(s, 200) == s

    def test_cut_landing_inside_a_trailing_hashtag_drops_the_fragment(self):
        """The exact live scenario: a long message ending in two tags,
        where the hard cut lands mid-way through the second tag's
        leading '#'."""
        from backend.api.algo import event_agents as ea
        prefix = "x" * 180
        s = f"{prefix} #market_status #via_market_status_alert"
        # The cut at 200 lands right after "...#market_status #" (the
        # dangling second tag's bare '#').
        result = ea._safe_truncate_message(s, 200)
        assert result == f"{prefix} #market_status"
        assert not result.endswith("#")
        assert "#via_market_status_alert" not in result

    def test_cut_landing_mid_word_with_no_hashtag_is_a_plain_hard_cut(self):
        """A cut that does NOT land inside a '#'-prefixed word is left
        as a plain hard cut — this function only special-cases the
        dangling-hashtag shape, not general word-wrapping."""
        from backend.api.algo import event_agents as ea
        s = "a" * 210
        result = ea._safe_truncate_message(s, 200)
        assert result == "a" * 200

    def test_cut_landing_exactly_on_a_complete_hashtag_keeps_it(self):
        """The cut landing exactly at the end of a complete '#tag' (not
        mid-way through it) must keep that tag, not drop a complete,
        valid tag just because it happens to start with '#'."""
        from backend.api.algo import event_agents as ea
        s = "x" * 190 + " #ok"
        assert len(s) == 194
        result = ea._safe_truncate_message(s, 194)
        assert result == s

    def test_no_space_at_all_before_the_cut_still_handled(self):
        """Degenerate case — the entire string up to the cut is one
        unbroken '#...' run with no space at all. Must not raise, and
        must not return a dangling fragment."""
        from backend.api.algo import event_agents as ea
        s = "#" + ("a" * 210)
        result = ea._safe_truncate_message(s, 200)
        assert result == ""


class TestAgentTagLineOwnLine:
    """`_send_channel`'s trailing tag line starts its own line now (a
    single `\\n`), not a blank-paragraph gap (`\\n\\n`) and not glued
    onto the body's own last line with a bare space.

    History: the original 2026-11-05 fix (operator: "the tags should be
    on the same line") removed the old `\\n\\n` blank-paragraph gap by
    appending the tag with a single space instead. The SAME DAY, a live
    order-fill alert (a multi-line structured body ending in
    "Order id: N") showed the tag read as a run-on continuation of that
    line — operator: "the tags at the bottom are not starting in a new
    line". Amended to a single `\\n`: the tag gets its own line, but
    never a blank-paragraph gap."""

    @pytest.mark.asyncio
    async def test_tag_line_starts_on_its_own_new_line(self, senders):
        from backend.api.algo import event_agents as ea
        ch = {"channel": "telegram", "enabled": True}
        out = ("Title", "Body text", "Body text")
        agent = SimpleNamespace(slug="some-agent")
        rec = {"extra": {"agent_id": None, "agent_name": None}}

        await ea._send_channel(ch, out, agent, rec)

        sent_body = senders["tg"][0][1]
        assert "\n\n" not in sent_body, "tag must not sit in its own blank paragraph"
        assert sent_body == "Body text\n#manual #via_some_agent"
        assert sent_body.splitlines()[-1] == "#manual #via_some_agent"


class TestAgentTagLineDeduped:
    """2026-11-05 live operator report: "same tag is repeating multiple
    places. show only unique tags in alerts". The action-agent and
    alert-agent tokens can genuinely resolve to the same label — e.g.
    both default to "manual" when neither the triggering order nor the
    dispatching agent record carries a real agent identity. Before this
    fix the tag line always showed both tokens verbatim, so it could
    read "#manual #manual". `_agent_tag_line` now dedupes, preserving
    the action-agent-first ordering when only one survives."""

    @pytest.mark.asyncio
    async def test_duplicate_action_and_alert_agent_collapses_to_one_tag(self, senders):
        from backend.api.algo import event_agents as ea
        ch = {"channel": "telegram", "enabled": True}
        out = ("Title", "Body text", "Body text")
        # Agent's own slug/name resolve to "manual" via
        # `_alert_agent_source_slug`'s fallback when it finds no
        # `ALERT_EVENT_DISPATCH` entry and the agent itself has no
        # distinct slug/name — mirrored here with a slug that itself
        # sanitises to "manual" so both tokens collide.
        agent = SimpleNamespace(slug="manual", name=None)
        rec = {"extra": {"agent_id": None, "agent_name": None}}

        await ea._send_channel(ch, out, agent, rec)

        sent_body = senders["tg"][0][1]
        tag_line = sent_body.splitlines()[-1]
        assert tag_line == "#manual", f"expected deduped single tag, got {tag_line!r}"

    @pytest.mark.asyncio
    async def test_distinct_action_and_alert_agent_keeps_both_tags(self, senders):
        from backend.api.algo import event_agents as ea
        ch = {"channel": "telegram", "enabled": True}
        out = ("Title", "Body text", "Body text")
        agent = SimpleNamespace(slug="some-agent")
        rec = {"extra": {"agent_id": None, "agent_name": None}}

        await ea._send_channel(ch, out, agent, rec)

        sent_body = senders["tg"][0][1]
        tag_line = sent_body.splitlines()[-1]
        assert tag_line == "#manual #via_some_agent", f"expected both distinct tags, got {tag_line!r}"

    @pytest.mark.asyncio
    async def test_system_alert_stamping_its_own_agent_id_dedupes_by_id_not_string(self, senders):
        """2026-11-06 live operator report: "market status alert shows
        #market_status and #via_market_status_alert which are very
        similar". A system/scheduled alert (market status, deploy sync)
        stamps its OWN agent_id/name as the record's action-agent
        identity — `resolve_origin` reads `agent_name` ("Market
        status" -> `market_status`), while `_alert_agent_source_slug`
        reads the SAME agent's `.slug` ("market-status-alert" ->
        `market_status_alert`) — two different source fields for the
        identical agent, so plain string-equality dedup can't catch it.
        Must collapse to the alert-agent's tag alone when the record's
        own agent_id equals the dispatching agent's real id."""
        from backend.api.algo import event_agents as ea
        ch = {"channel": "telegram", "enabled": True}
        out = ("Title", "Body text", "Body text")
        agent = SimpleNamespace(id=42, slug="market-status-alert")
        rec = {"extra": {"agent_id": 42, "agent_name": "Market status"}}

        await ea._send_channel(ch, out, agent, rec)

        sent_body = senders["tg"][0][1]
        tag_line = sent_body.splitlines()[-1]
        assert tag_line == "#via_market_status_alert", f"expected one deduped-by-id tag, got {tag_line!r}"

    @pytest.mark.asyncio
    async def test_different_agent_ids_are_never_deduped_even_if_labels_would_collide(self, senders):
        """Guard against the by-id branch over-firing: a genuinely
        different real agent_id must keep both tags even if it happens
        to share the dispatching agent's id by coincidence is excluded
        — this only tests the common distinct-id case stays unaffected."""
        from backend.api.algo import event_agents as ea
        ch = {"channel": "telegram", "enabled": True}
        out = ("Title", "Body text", "Body text")
        agent = SimpleNamespace(id=42, slug="market-status-alert")
        rec = {"extra": {"agent_id": 7, "agent_name": "Chase close positions"}}

        await ea._send_channel(ch, out, agent, rec)

        sent_body = senders["tg"][0][1]
        tag_line = sent_body.splitlines()[-1]
        assert tag_line == "#chase_close_positions #via_market_status_alert", f"got {tag_line!r}"


class TestAlertAgentTagPrefersHumanReadableName:
    """2026-11-06 fix (operator live report: "check the agent name and
    make them relavent. I see something like _rich in agent name and
    tag. It does not look appropriate.").

    Confirmed against the real last loss-guard breach on prod
    (agent_events id 3463, `loss-positions-total`, 2026-11-06 12:41:18
    UTC, dispatched by `RICH_ALERT_AGENT`, slug `agent-alert-rich`, DB
    id 62, DB `name` "Agent alert"). Before this fix,
    `_alert_agent_source_slug`'s fallback preferred `agent.slug` over
    `agent.name`, so every rich-alert breach — this loss-guard alert
    included — carried a trailing `#via_agent_alert_rich` tag: a raw
    kebab-case internal slug, not something an operator recognizes as
    meaningful. `Agent.name` is the column this codebase documents as
    "the human-readable display name shown in alerts" (see
    `models.py`'s own `Agent.name` comment) — `_alert_agent_source_slug`
    now prefers it. This is deliberately NOT a slug rename:
    `ALERT_EVENT_DISPATCH`'s own `source_slug` branch (used for the 16
    collapsed/retired detector events) is untouched and still resolves
    to the retired detector's own slug."""

    @pytest.mark.asyncio
    async def test_rich_alert_tag_shows_human_name_not_rich_suffixed_slug(self, senders):
        from backend.api.algo import event_agents as ea
        ch = {"channel": "telegram", "enabled": True}
        out = ("Title", "Body text", "Body text")
        # Real production values for RICH_ALERT_AGENT (DB id 62,
        # slug "agent-alert-rich", name "Agent alert" — confirmed via
        # `SELECT id, slug, name FROM agents WHERE slug='agent-alert-rich'`
        # on prod) dispatching the real loss-positions-total breach
        # shape (agent_id=36, agent_name="Positions total loss
        # guardrail", alert_event="rich_alert", tier="critical").
        agent = SimpleNamespace(id=62, slug="agent-alert-rich", name="Agent alert")
        rec = {"extra": {"alert_event": "rich_alert", "agent_id": 36,
                          "agent_name": "Positions total loss guardrail",
                          "tier": "critical"},
               "level": "CRITICAL"}

        await ea._send_channel(ch, out, agent, rec)

        sent_body = senders["tg"][0][1]
        tag_line = sent_body.splitlines()[-1]
        assert "rich" not in tag_line, (
            f"alert-agent tag must not leak the internal 'agent-alert-rich' "
            f"slug fragment, got {tag_line!r}")
        assert tag_line == "#positions_total_loss_guardrail #via_agent_alert #critical", (
            f"got {tag_line!r}")

    @pytest.mark.asyncio
    async def test_collapsed_event_still_shows_retired_detector_slug(self, senders):
        """The `ALERT_EVENT_DISPATCH['source_slug']` branch (used by the
        3 generic post-collapse channel agents for one of the 16
        collapsed/retired detector events) is a different code path and
        must be unaffected by the name-preference fallback fix above."""
        from backend.api.algo import event_agents as ea
        ch = {"channel": "telegram", "enabled": True}
        out = ("Title", "Body text", "Body text")
        # A generic post-collapse channel agent's own name is generic
        # ("Alert channel: Telegram") — the whole point of the
        # `source_slug` branch is to resolve to the ORIGINAL retired
        # detector's slug instead, regardless of name preference.
        agent = SimpleNamespace(id=99, slug="alert-channel-telegram",
                                name="Alert channel: Telegram")
        rec = {"extra": {"alert_event": "cancel_unconfirmed"}}

        await ea._send_channel(ch, out, agent, rec)

        sent_body = senders["tg"][0][1]
        tag_line = sent_body.splitlines()[-1]
        assert "chase_cancel_alert" in tag_line, f"got {tag_line!r}"
        assert "alert_channel" not in tag_line, f"got {tag_line!r}"


class TestBareTwoTupleRenderersSendAgentLabelAtTop:
    """2026-11-05 live operator report: "in order fill alert agent label
    is not showing at the top. the tags at the bottom are not starting
    in a new line."

    Root cause (two parts, same bug): `_render_fill` and five sibling
    renderers (`_render_chase_cancel`, `_render_partial_gtt`,
    `_render_template_attach`, `_render_order_correction`,
    `_render_gtt_not_accepted`) each build their own `format_
    notification_header()`-first `body`, but returned a bare
    `(title, body)` 2-tuple — leaving `tg` (out[2]) unset. The real
    `_send_telegram_html(title, body, tg)` sender falls back to
    `tg or f"{title}\\n{body}"`, which prepended a redundant title line
    ahead of `body`, pushing the real "Agent: ..." origin line down to
    line 2 instead of the top. Fixed by returning `title, body, body`
    (matching the established convention every other renderer in this
    file already uses — `_render_order_cancelled`/`_render_action_
    notify`/`_render_rich_alert`/etc.).

    This test drives `_render_fill` through the real `_send_channel`
    with a real (unmocked) `_send_telegram_html`, asserting on the exact
    string that would actually be sent — the level every golden test in
    this file operates at, but isolated to just this one defect so a
    future regression here fails loudly and specifically."""

    @pytest.mark.asyncio
    async def test_fill_alert_agent_line_is_the_first_line_sent_to_telegram(self, monkeypatch):
        # Deliberately NOT the `senders` fixture — that fixture replaces
        # `CHANNELS["telegram"]` itself, bypassing the real
        # `_send_telegram_html` fallback (`tg or f"{title}\n{body}"`)
        # entirely. This test exists specifically to exercise that real
        # fallback, so it mocks only the lowest-level `_send_telegram`.
        import backend.shared.helpers.alert_utils as au
        from backend.api.algo import event_agents as ea
        tg_sent = []
        monkeypatch.setattr(au, "_send_telegram", lambda msg, **k: tg_sent.append(msg))

        rec = {"ts": None, "extra": {
            "order_id": 7, "account": "ZG0790", "symbol": "CRUDEOIL26OCTFUT",
            "exchange": "MCX", "transaction_type": "SELL", "quantity": 1,
            "fill_price": 8750.0, "product": "NRML", "engine": "live", "agent_name": None,
        }}
        out = ea._render_fill(rec)
        agent = SimpleNamespace(slug="fill-alert", tier="info")
        ch = {"channel": "telegram", "enabled": True}

        await ea._send_channel(ch, out, agent, rec)

        sent = tg_sent[0]
        first_line = sent.splitlines()[0]
        assert first_line.startswith("Agent: "), (
            f"Agent line must be the FIRST line sent to Telegram, got: {first_line!r}\nFull: {sent!r}"
        )
        assert not sent.startswith("Order filled:"), (
            "the redundant title must not be prepended ahead of the real origin line"
        )
        # Tags on their own line, not glued onto "Order id: 7".
        assert "Order id: 7\n#manual #via_fill_alert" in sent
        assert "Order id: 7 #manual" not in sent

    @pytest.mark.asyncio
    async def test_chase_cancel_agent_line_is_the_first_line_sent_to_telegram(self, monkeypatch):
        """Same defect class, second renderer — chase-cancel's own
        format_notification_header()-first body must also reach Telegram
        with the origin line first, not behind a redundant title.

        2026-11-06 rebuild (operator SSOT instruction) — the real
        producer (`chase.py`) now also sets `source_type`/`source_name`,
        so the header reads "Source: chase" instead of "Agent: manual"
        — still the first line, same invariant."""
        import backend.shared.helpers.alert_utils as au
        from backend.api.algo import event_agents as ea
        tg_sent = []
        monkeypatch.setattr(au, "_send_telegram", lambda msg, **k: tg_sent.append(msg))

        rec = {"extra": {
            "agent_id": None, "transaction_type": "BUY", "symbol": "NIFTY26OCTFUT",
            "order_id": "O1", "account": "ZG0790", "attempt": 2,
            "quantity": 100, "remaining_qty": 60,
            "source_type": "process", "source_name": "chase",
        }}
        out = ea._render_chase_cancel(rec)
        agent = SimpleNamespace(slug="chase-cancel-alert", tier="high")
        ch = {"channel": "telegram", "enabled": True}

        await ea._send_channel(ch, out, agent, rec)

        sent = tg_sent[0]
        assert sent.splitlines()[0].startswith("Source: ")
        assert not sent.startswith("Chase cancel unconfirmed")


async def _async_empty_agents():
    return []


class _FakeEventsLogger:
    """Captures `.info`/`.warning` calls the same way `_FakeTraceLogger`
    above captures `.debug`/`.warning` — used here to verify the
    2026-11-18 temporary `_send_channel` audit-trace instrumentation
    (success + failure + capability-gate-skip lines) without touching a
    real logger/log_events."""

    def __init__(self):
        self.info_calls: list[str] = []
        self.warning_calls: list[str] = []

    def info(self, msg, *args):
        self.info_calls.append(msg % args if args else msg)

    def warning(self, msg, *args):
        self.warning_calls.append(msg % args if args else msg)


@pytest.mark.asyncio
async def test_send_channel_trace_logs_success_and_stays_non_alert_shaped(monkeypatch, senders):
    """2026-11-18 temporary audit instrumentation: a successful channel
    send logs one INFO 'send-returned' trace line through `_EVENTS_LOGGER`
    (NOT this module's own skip-listed `_logger` — a skip-listed logger
    would make the trace invisible to the exact log_events-table audit
    it exists to support). The trace must never itself become a second
    alertable record: no known alert tag is ever stamped on it, so
    `_looks_alert_shaped()` — the function `UNROUTED_ALERT_AGENT`'s own
    catch-all scan relies on — must read False for it, and it must never
    match ERROR_AGENT's own catch-all condition either."""
    fake = _FakeEventsLogger()
    monkeypatch.setattr(event_agents, "_EVENTS_LOGGER", fake)
    ch = {"channel": "telegram", "enabled": True}
    out = ("Title", "Body")
    agent = SimpleNamespace(slug="t", tier="medium")

    sent = await event_agents._send_channel(ch, out, agent, {"extra": {"alert_event": "filled"}})

    assert sent is True
    assert len(fake.info_calls) == 1
    assert len(fake.warning_calls) == 0
    msg = fake.info_calls[0]
    assert "send-returned" in msg
    assert "channel=telegram" in msg
    assert "agent=t" in msg
    assert "alert_event=filled" in msg

    # The trace record itself must never look alert-shaped (no known
    # alert tag), and must never match ERROR_AGENT's own condition.
    fake_rec = {"level": "INFO", "tags": ["info", "events"], "extra": {}, "message": msg}
    assert event_agents._looks_alert_shaped(fake_rec) is False
    error_agent = SimpleNamespace(conditions=event_agents.ERROR_AGENT["conditions"])
    assert event_agents._record_matches_any_agent(fake_rec, [error_agent]) is False


@pytest.mark.asyncio
async def test_send_channel_trace_logs_failure_without_changing_return_value(monkeypatch):
    """A channel send that raises still returns False exactly as before
    (zero behavior change) — the new WARNING trace line is purely
    additive. WARNING (never ERROR) is load-bearing: `tags_for()` only
    auto-stamps the 'error' tag for an ERROR/CRITICAL record, and
    ERROR_AGENT's catch-all is `tag="error", min_level="ERROR"` — a
    WARNING-level trace structurally cannot match it, so this
    instrumentation can never recursively re-enter the dispatch
    pipeline, even though it is reporting the exact kind of send
    failure ERROR_AGENT exists to catch elsewhere in the system."""
    import backend.shared.helpers.utils as u
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    fake = _FakeEventsLogger()
    monkeypatch.setattr(event_agents, "_EVENTS_LOGGER", fake)

    def _boom(title, body, tg, **_kw):
        raise RuntimeError("boom: connection refused")

    monkeypatch.setitem(event_agents.CHANNELS, "telegram", ("telegram", _boom))
    ch = {"channel": "telegram", "enabled": True}
    out = ("Title", "Body")
    agent = SimpleNamespace(slug="t", tier="medium")

    sent = await event_agents._send_channel(ch, out, agent, {"extra": {"alert_event": "filled"},
                                                               "logger": "backend.brokers.kite_ticker",
                                                               "process": "conn"})

    assert sent is False
    assert len(fake.warning_calls) == 1
    assert len(fake.info_calls) == 0
    msg = fake.warning_calls[0]
    assert "FAILED" in msg
    assert "channel=telegram" in msg
    assert "agent=t" in msg
    assert "alert_event=filled" in msg
    assert "rec_logger=backend.brokers.kite_ticker" in msg
    assert "rec_process=conn" in msg
    assert "boom: connection refused" in msg

    # Same non-recursion guarantee as the success path.
    fake_rec = {"level": "WARNING", "tags": ["warning", "events"], "extra": {}, "message": msg}
    assert event_agents._looks_alert_shaped(fake_rec) is False
    error_agent = SimpleNamespace(conditions=event_agents.ERROR_AGENT["conditions"])
    assert event_agents._record_matches_any_agent(fake_rec, [error_agent]) is False


@pytest.mark.asyncio
async def test_send_channel_trace_logs_capability_gate_skip(monkeypatch):
    """The silent early-return when a channel's capability is disabled
    also gets one additive INFO trace line, so a future audit can tell
    'never attempted' apart from 'attempted and failed'."""
    import backend.shared.helpers.utils as u
    monkeypatch.setattr(u, "is_enabled", lambda cap: False)
    fake = _FakeEventsLogger()
    monkeypatch.setattr(event_agents, "_EVENTS_LOGGER", fake)
    ch = {"channel": "telegram", "enabled": True, "gate": True}
    out = ("Title", "Body")
    agent = SimpleNamespace(slug="t", tier="medium")

    sent = await event_agents._send_channel(ch, out, agent)

    assert sent is False
    assert len(fake.info_calls) == 1
    msg = fake.info_calls[0]
    assert "skipped" in msg
    assert "channel=telegram" in msg
    assert "agent=t" in msg


class _ExplodingEventsLogger:
    """`.info`/`.warning` both raise — exercises the 2026-11-18 trace
    helpers' own swallow-all-exceptions `try/except Exception: pass`
    (`_log_channel_send_trace_skipped` / `_log_channel_send_trace_outcome`,
    extracted from `_send_channel` purely for the radon CC gate). A
    broken trace logger must never change `_send_channel`'s own return
    value on any of the three paths — skip, failure, success."""

    def info(self, *_a, **_kw):
        raise RuntimeError("trace sink down")

    def warning(self, *_a, **_kw):
        raise RuntimeError("trace sink down")


@pytest.mark.asyncio
async def test_send_channel_survives_broken_trace_logger_on_all_three_paths(monkeypatch):
    """A trace-logger failure is purely diagnostic noise — it must never
    propagate out of `_send_channel` and must never flip a real send
    outcome, on the skip, failure, and success paths alike."""
    import backend.shared.helpers.utils as u
    monkeypatch.setattr(event_agents, "_EVENTS_LOGGER", _ExplodingEventsLogger())
    agent = SimpleNamespace(slug="t", tier="medium")
    out = ("Title", "Body")

    # Skip path (capability gate off).
    monkeypatch.setattr(u, "is_enabled", lambda cap: False)
    skip_ch = {"channel": "telegram", "enabled": True, "gate": True}
    assert await event_agents._send_channel(skip_ch, out, agent) is False

    monkeypatch.setattr(u, "is_enabled", lambda cap: True)

    # Failure path (the real sender raises).
    def _boom(title, body, tg, **_kw):
        raise RuntimeError("boom")
    monkeypatch.setitem(event_agents.CHANNELS, "telegram", ("telegram", _boom))
    fail_ch = {"channel": "telegram", "enabled": True}
    assert await event_agents._send_channel(fail_ch, out, agent, {"extra": {}}) is False

    # Success path (the real sender returns normally).
    sent_calls = []
    monkeypatch.setitem(
        event_agents.CHANNELS, "telegram",
        ("telegram", lambda t, b, *_a, **_kw: sent_calls.append((t, b))),
    )
    assert await event_agents._send_channel(fail_ch, out, agent, {"extra": {}}) is True
    assert len(sent_calls) == 1
    assert sent_calls[0][0] == "Title"
    assert sent_calls[0][1].startswith("Body")
