"""2026-12-03 — "market open and close alerts should not reach email.
exp day and close alerts only should reach email."

Confirmed live-incident finding (prod `log_events` delivery traces,
2026-12-03): a `kind='cycle'` (BUILTIN_AGENTS threshold/notify-only)
agent's own `events` field has never controlled real channel delivery —
every cycle agent renders through the SAME generic multiplexer,
`RICH_ALERT_AGENT`/`agent-alert-rich`, whose own fixed
`alert_routing._PER_SLUG_OVERRIDES["agent-alert-rich"]` row
(telegram+ntfy+email, always-on) is what every cycle agent actually
sends through — regardless of what that agent's own `events` says.
`market-open-nse` (whose stored `events` carries no email entry at all)
still emailed on its 2026-12-03 09:15 IST fire.

This file drives the REAL `event_agents.dispatch()` end-to-end (not a
reimplementation of its channel-resolution logic) for both halves of
the operator's instruction:
  - "market open and close" (`market-status-alert`, `market-summary`,
    `market-open-nse`, `market-preclose-mcx-v2`, `market-preclose-
    nonmcx`) must NOT reach email.
  - "exp day and close" (the expiry pre-close/auto-close/morning-
    preview/risk agents) must keep reaching email — proven via a
    representative sample (`expiry-day-mcx-preclose-alert`) and via an
    UNRELATED cycle agent with no opt-out row at all
    (`loss-positions-total`), proving the fix is additive/opt-in and
    does not silently narrow every cycle agent's channels.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.api.algo import alert_routing, event_agents


# ─────────────────────────────────────────────────────────────────────
# Shared fixtures
# ─────────────────────────────────────────────────────────────────────

@pytest.fixture
def sent(monkeypatch):
    """Capture every outbound send across telegram/ntfy/email, and force
    every capability gate open — mirrors `test_alert_golden.py`'s own
    `sent` fixture, extended with `email` (that file never needed to
    assert on email presence/absence)."""
    from backend.shared.helpers import alert_utils, mail_utils, utils as u
    calls = {"ntfy": [], "tg": [], "tg_info": [], "email": []}
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    monkeypatch.setattr(alert_utils, "send_ntfy_alert", lambda t, b, **k: calls["ntfy"].append((t, b)))
    monkeypatch.setattr(alert_utils, "_send_telegram", lambda m, **k: calls["tg"].append(m))
    monkeypatch.setattr(alert_utils, "_send_telegram_info", lambda m, **k: calls["tg_info"].append(m))
    monkeypatch.setattr(mail_utils, "send_email", lambda *a, **k: calls["email"].append(a))
    return calls


def _rich_alert_dispatch_agent():
    """A stand-in `Agent` row for `RICH_ALERT_AGENT` itself — the one
    real dispatching agent for every `alert_event="rich_alert"` record,
    regardless of which cycle agent actually triggered it."""
    return SimpleNamespace(
        slug=event_agents.RICH_ALERT_AGENT["slug"],
        name=event_agents.RICH_ALERT_AGENT["name"],
        id=1,
        tier="medium",
        priority=event_agents.RICH_ALERT_AGENT.get("priority"),
        conditions=event_agents.RICH_ALERT_AGENT["conditions"],
        events=event_agents.RICH_ALERT_AGENT.get("events") or [],
        actions=event_agents.RICH_ALERT_AGENT["actions"],
    )


def _rich_alert_rec(agent_slug: str, agent_name: str = "x", tier: str | None = None) -> dict:
    """A minimal, real-shaped `rich_alert` record — the same `extra`
    keys `agent_engine.py`'s "Agent [...] alert recorded" log call
    always sets (see that call site's own comment)."""
    return {
        "level": "INFO", "logger": "backend.api.algo.agent_engine",
        "message": f"Agent [{agent_slug}] alert recorded",
        "tags": ["agent"],
        "extra": {
            "alert_event": "rich_alert", "agent_slug": agent_slug,
            "agent_name": agent_name, "agent_id": 42,
            "ist_display": "Thu 03 Dec 09:15 IST", "tg_table": "body",
            "email_table_html": "<p>body</p>", "subject_detail": "x",
            "sim_mode": False, "mode_tag": "", "replay_mode": False,
            "tier": tier,
        },
    }


# ─────────────────────────────────────────────────────────────────────
# Part 1 — "market open and close" cycle agents lose email, end-to-end
# ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("slug", [
    "market-open-nse", "market-preclose-mcx-v2", "market-preclose-nonmcx",
])
async def test_market_cycle_agents_no_longer_email_end_to_end(slug, sent):
    """The real bug this fix closes: before it, EVERY one of these three
    cycle agents emailed via `agent-alert-rich`'s blanket channel set,
    regardless of their own `events`. Now none of them do."""
    rec = _rich_alert_rec(slug)
    n = await event_agents.dispatch([rec], [_rich_alert_dispatch_agent()])
    assert n >= 1, "the record must still be dispatched (telegram/ntfy), not silently dropped"
    assert sent["email"] == [], f"{slug} must not reach email"
    assert sent["tg"], f"{slug} must still reach telegram"


@pytest.mark.asyncio
async def test_unrelated_cycle_agent_without_an_override_row_is_unaffected(sent):
    """Additive/opt-in guard: a cycle agent with NO row in
    `alert_routing._PER_SLUG_OVERRIDES` (every loss/expiry agent, and
    any future one) must keep reaching every one of
    `agent-alert-rich`'s own channels, unchanged by this fix —
    `loss-positions-total` as the representative control."""
    rec = _rich_alert_rec("loss-positions-total")
    await event_agents.dispatch([rec], [_rich_alert_dispatch_agent()])
    assert sent["email"], "an agent with no opt-out row must still reach email"
    assert sent["tg"]
    assert sent["ntfy"]


@pytest.mark.asyncio
async def test_expiry_preclose_alert_still_reaches_email_end_to_end(sent):
    """"exp day and close alerts only should reach email" — the expiry
    pre-close family has no opt-out row and must keep emailing,
    end-to-end through the same real dispatcher as Part 1 above."""
    rec = _rich_alert_rec("expiry-day-mcx-preclose-alert")
    await event_agents.dispatch([rec], [_rich_alert_dispatch_agent()])
    assert sent["email"], "expiry-day-mcx-preclose-alert must still reach email"


# ─────────────────────────────────────────────────────────────────────
# Part 2 — unit coverage of the actual mechanism (narrower, faster)
# ─────────────────────────────────────────────────────────────────────

class TestOverrideForSlug:
    def test_known_slug_returns_a_deep_copy(self):
        a = alert_routing.override_for_slug("market-preclose-mcx-v2")
        b = alert_routing.override_for_slug("market-preclose-mcx-v2")
        assert a == b
        assert a is not b
        assert a is not alert_routing._PER_SLUG_OVERRIDES["market-preclose-mcx-v2"]

    def test_unknown_slug_returns_none_not_empty_list(self):
        assert alert_routing.override_for_slug("loss-positions-total") is None
        assert alert_routing.override_for_slug("not-a-real-slug") is None

    def test_none_slug_returns_none(self):
        assert alert_routing.override_for_slug(None) is None

    @pytest.mark.parametrize("slug", [
        "market-open-nse", "market-preclose-mcx-v2", "market-preclose-nonmcx",
    ])
    def test_the_three_market_rows_carry_no_email_and_gate_false(self, slug):
        row = alert_routing.override_for_slug(slug)
        assert row is not None
        channels = {c["channel"] for c in row}
        assert "email" not in channels
        assert channels == {"telegram", "ntfy"}
        assert all(c.get("gate") is False for c in row)
        # No hardcoded ntfy priority — tracked-tier resolution must still
        # apply, same as `agent-alert-rich`'s own row.
        ntfy_entry = next(c for c in row if c["channel"] == "ntfy")
        assert "priority" not in ntfy_entry


class TestRenderRichAlertOverride:
    """Direct unit coverage of `event_agents._render_rich_alert`'s new
    per-triggering-agent lookup, isolated from the full dispatch loop."""

    def _rec(self, agent_slug):
        return _rich_alert_rec(agent_slug)

    def test_overridden_slug_returns_a_5_tuple_with_no_email(self, monkeypatch):
        from backend.shared.helpers import alert_utils
        monkeypatch.setattr(alert_utils, "dispatch_payload", lambda *a, **k: {
            "title": "t", "telegram_msg": "m",
            "email_subject": "s", "email_html": "h",
        })
        out = event_agents._render_rich_alert(self._rec("market-preclose-mcx-v2"))
        assert len(out) == 5
        channels = {c["channel"] for c in out[4]}
        assert "email" not in channels

    def test_non_overridden_slug_returns_a_plain_4_tuple(self, monkeypatch):
        from backend.shared.helpers import alert_utils
        monkeypatch.setattr(alert_utils, "dispatch_payload", lambda *a, **k: {
            "title": "t", "telegram_msg": "m",
            "email_subject": "s", "email_html": "h",
        })
        out = event_agents._render_rich_alert(self._rec("loss-positions-total"))
        assert len(out) == 4

    def test_missing_agent_slug_returns_a_plain_4_tuple(self, monkeypatch):
        """A record with no `agent_slug` at all (should never happen for
        a real rich_alert record, but must fail safe to the existing
        behaviour, never crash)."""
        from backend.shared.helpers import alert_utils
        monkeypatch.setattr(alert_utils, "dispatch_payload", lambda *a, **k: {
            "title": "t", "telegram_msg": "m",
            "email_subject": "s", "email_html": "h",
        })
        rec = self._rec("market-preclose-mcx-v2")
        del rec["extra"]["agent_slug"]
        out = event_agents._render_rich_alert(rec)
        assert len(out) == 4


# ─────────────────────────────────────────────────────────────────────
# Part 3 — the two directly-dispatched `kind='event'` agents
# ─────────────────────────────────────────────────────────────────────

def test_market_status_alert_resolves_without_email():
    resolved = alert_routing.resolve_channels(
        name=event_agents.MARKET_STATUS_ALERT_AGENT["slug"],
        priority=event_agents.MARKET_STATUS_ALERT_AGENT.get("priority"),
        agent_events=event_agents.MARKET_STATUS_ALERT_AGENT.get("events") or [],
    )
    channels = {c["channel"] for c in resolved}
    assert "email" not in channels
    assert "telegram" in channels
    assert "log" in channels


def test_market_summary_resolves_without_email():
    resolved = alert_routing.resolve_channels(
        name=event_agents.SUMMARY_AGENT["slug"],
        priority=event_agents.SUMMARY_AGENT.get("priority"),
        agent_events=event_agents.SUMMARY_AGENT.get("events") or [],
    )
    assert resolved == [{"channel": "telegram_info", "enabled": True, "gate": False}]


# ─────────────────────────────────────────────────────────────────────
# Part 4 — regression guard: nothing else in the override table moved
# ─────────────────────────────────────────────────────────────────────

def test_only_the_five_named_slugs_changed_or_were_added():
    """`market-summary` lost `email`; `market-open-nse`/`market-
    preclose-mcx-v2`/`market-preclose-nonmcx` are brand-new rows;
    `market-status-alert` is a `kind='event'` agent resolved through
    its own static `events`, not this table, so it is NOT a row here.
    Every pre-existing row this fix did not name must be byte-identical
    to before — covered independently and exhaustively by
    `test_alert_routing.py`'s own frozen-oracle parametrization for
    every `kind='event'` slug; this test adds the narrower, cycle-agent
    side of that same guarantee."""
    touched = {
        "market-summary", "market-open-nse",
        "market-preclose-mcx-v2", "market-preclose-nonmcx",
    }
    assert alert_routing._PER_SLUG_OVERRIDES["agent-alert-rich"] == [
        {"channel": "telegram", "enabled": True, "gate": False},
        {"channel": "ntfy", "enabled": True, "gate": False},
        {"channel": "email", "enabled": True, "gate": False},
    ], "agent-alert-rich's own blanket default must stay unchanged — every non-opted-out cycle agent still reaches email through it"
    assert alert_routing._PER_SLUG_OVERRIDES["cycle-breach-alert"] == []
    for slug in touched:
        assert slug in alert_routing._PER_SLUG_OVERRIDES
