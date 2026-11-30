"""Tests for the R2 audit fix (2026-11-29) — the
`expiry-day-{mcx,nse}-itm-auto-close` cooldown migration.

Background (R2 finding): `_EXPIRY_HOLD_RELEASE_POLICY["after_min"]`
(actions_live.py) plus these two agents' own 30-minute `cooldown_minutes`
meant a leg whose first ~100-second HIGH-tier chase attempt failed got
essentially no further automatic retry until the agent's next scheduled
fire — which could already be too close to the real close (chase refuses
once the exchange is shut). Both values were lowered 30 -> 15 to roughly
double the number of automatic retry windows inside the SAME 60-minute
pre-close scan range (the window's own start/end,
`is_{mcx,nse}_expiry_preclose_close_window`, is unchanged).

`cooldown_minutes` is never force-synced on an ordinary restart
(`_ae_sync_existing_builtin`'s own docstring), so the code-level 30 -> 15
change is structurally inert against an already-seeded DB row without a
dedicated migration — this file tests that migration,
`_ae_sync_expiry_auto_close_cooldown()`, mirroring the exact safety
contract `_ae_sync_expiry_risk_alert_cooldown`/`_ae_sync_divergence_cooldown`
already established (value-gated to the precise stale value, slug-scoped,
never touching an operator-customized row).
"""
from __future__ import annotations

import inspect

import pytest

from backend.api.algo.actions_live import _EXPIRY_HOLD_RELEASE_POLICY
from backend.api.algo.agent_engine import (
    BUILTIN_AGENTS,
    _ae_sync_existing_builtin,
    _ae_sync_expiry_auto_close_cooldown,
)

_SLUGS = ["expiry-day-mcx-itm-auto-close", "expiry-day-nse-itm-auto-close"]


def _agent(slug: str) -> dict:
    return next(a for a in BUILTIN_AGENTS if a["slug"] == slug)


class _Row:
    """Minimal stand-in for an `Agent` ORM row — only the attribute this
    migration reads/writes is needed."""
    pass


class TestExpiryAutoCloseCooldownMigration:
    """Direct unit tests of `_ae_sync_expiry_auto_close_cooldown`."""

    @pytest.mark.parametrize("slug", _SLUGS)
    def test_sync_force_upgrades_a_stale_30min_row(self, slug):
        existing = _Row()
        existing.cooldown_minutes = 30
        agent_def = _agent(slug)

        _ae_sync_expiry_auto_close_cooldown(existing, agent_def)

        assert existing.cooldown_minutes == 15

    @pytest.mark.parametrize("slug", _SLUGS)
    def test_sync_is_a_no_op_once_already_at_15(self, slug):
        """A row already migrated (or freshly seeded post-fix) must not
        be touched a second time — this is a value-gate, not an
        unconditional overwrite."""
        existing = _Row()
        existing.cooldown_minutes = 15
        agent_def = _agent(slug)

        _ae_sync_expiry_auto_close_cooldown(existing, agent_def)

        assert existing.cooldown_minutes == 15

    @pytest.mark.parametrize("slug", _SLUGS)
    def test_sync_leaves_an_operator_customized_cooldown_alone(self, slug):
        """An operator who deliberately set a DIFFERENT cooldown (not the
        stale stock 30) is never force-upgraded — the migration can only
        ever fire against the exact pre-fix stock value."""
        existing = _Row()
        existing.cooldown_minutes = 45  # operator's own custom value
        agent_def = _agent(slug)

        _ae_sync_expiry_auto_close_cooldown(existing, agent_def)

        assert existing.cooldown_minutes == 45

    def test_sync_is_slug_gated_and_no_op_for_other_agents(self):
        """A 30-min cooldown on an unrelated agent must never be migrated
        by this expiry-auto-close-only function."""
        existing = _Row()
        existing.cooldown_minutes = 30
        agent_def = _agent("expiry-day-mcx-preclose-alert")  # unrelated sibling, also 30

        _ae_sync_expiry_auto_close_cooldown(existing, agent_def)

        assert existing.cooldown_minutes == 30, (
            "a 30-min cooldown on an unrelated agent must never be "
            "force-upgraded by this expiry-auto-close-only migration"
        )

    def test_wiring_present_in_sync_existing_builtin(self):
        """`_ae_sync_existing_builtin` must actually call this migration
        — a correct migration function that's never invoked on restart
        is exactly as inert as having none at all."""
        src = inspect.getsource(_ae_sync_existing_builtin)
        assert "_ae_sync_expiry_auto_close_cooldown(existing, agent_def)" in src

    def test_code_default_is_15_for_both_agents(self):
        """Guard against a future edit silently reverting this fix — if
        the code default ever drifts back to 30, this migration's own
        value-gate (`== 30`) would become a permanent no-op forever."""
        mcx = _agent("expiry-day-mcx-itm-auto-close")
        nse = _agent("expiry-day-nse-itm-auto-close")
        assert mcx["cooldown_minutes"] == 15
        assert nse["cooldown_minutes"] == 15


class TestExpiryHoldReleasePolicyAfterMin:
    """The paired, non-agent-table half of R2 — `_EXPIRY_HOLD_RELEASE_POLICY`
    (actions_live.py) is a plain module-level dict (no DB row, no
    migration needed), so this just pins the new value directly."""

    def test_after_min_is_15_not_30(self):
        assert _EXPIRY_HOLD_RELEASE_POLICY["after_min"] == 15

    def test_floor_tier_is_unchanged(self):
        """Only `after_min` changed — `floor_tier` (which governs the
        close_time-minus-chase-worst-case clamp) is untouched by R2."""
        assert _EXPIRY_HOLD_RELEASE_POLICY["floor_tier"] == "high"


# ---------------------------------------------------------------------------
# R7 (2026-11-29 audit) — the morning-preview pair's shared-topic fix.
#
# Investigation (per the audit instruction to check for a reopened
# dedup/double-alert interaction before shipping): grepped every literal
# `topic="expiry_warning"` / `"topic": "expiry_warning"` in
# agent_engine.py. Found exactly three readers/writers of the bare
# "expiry_warning" topic: this pair, plus the legacy
# `expiry-day-positions-alert` ("Ships INACTIVE" — force-synced back to
# inactive on every restart, never actually participates in a live
# run_cycle tick). `expiry-nfo-risk-alert`/`expiry-mcx-risk-alert` already
# moved off this topic in their own 2026-11-26 split; the
# `_EXPIRY_RISK_AGENT_DEFAULTS["topic"]` default is dead for topic
# purposes since both entries set their own `"topic"` key explicitly.
# Conclusion: this migration removes a live-but-narrow restart-race risk
# (both conditions true on the FIRST post-restart tick, one agent's
# matches silently merged into the other's alert body) and does not
# reopen any existing, intentional same-topic dedup.
# ---------------------------------------------------------------------------

_MORNING_PREVIEW_SLUGS = ["expiry-day-mcx-morning-preview", "expiry-day-nse-morning-preview"]


class TestExpiryMorningPreviewTopicMigration:
    """Direct unit tests of `_ae_sync_expiry_morning_preview_topic`."""

    @pytest.mark.parametrize("slug", _MORNING_PREVIEW_SLUGS)
    def test_sync_force_upgrades_a_stale_shared_topic_row(self, slug):
        from backend.api.algo.agent_engine import (
            BUILTIN_AGENTS, _ae_sync_expiry_morning_preview_topic,
        )

        existing = _Row()
        existing.topic = "expiry_warning"
        agent_def = next(a for a in BUILTIN_AGENTS if a["slug"] == slug)

        _ae_sync_expiry_morning_preview_topic(existing, agent_def)

        assert existing.topic == agent_def["topic"]
        assert existing.topic != "expiry_warning"

    @pytest.mark.parametrize("slug", _MORNING_PREVIEW_SLUGS)
    def test_sync_is_a_no_op_once_already_migrated(self, slug):
        from backend.api.algo.agent_engine import (
            BUILTIN_AGENTS, _ae_sync_expiry_morning_preview_topic,
        )

        agent_def = next(a for a in BUILTIN_AGENTS if a["slug"] == slug)
        existing = _Row()
        existing.topic = agent_def["topic"]

        _ae_sync_expiry_morning_preview_topic(existing, agent_def)

        assert existing.topic == agent_def["topic"]

    @pytest.mark.parametrize("slug", _MORNING_PREVIEW_SLUGS)
    def test_sync_leaves_an_operator_customized_topic_alone(self, slug):
        from backend.api.algo.agent_engine import (
            BUILTIN_AGENTS, _ae_sync_expiry_morning_preview_topic,
        )

        existing = _Row()
        existing.topic = "my_custom_topic"  # operator's own choice
        agent_def = next(a for a in BUILTIN_AGENTS if a["slug"] == slug)

        _ae_sync_expiry_morning_preview_topic(existing, agent_def)

        assert existing.topic == "my_custom_topic"

    def test_sync_is_slug_gated_and_no_op_for_other_agents(self):
        from backend.api.algo.agent_engine import (
            BUILTIN_AGENTS, _ae_sync_expiry_morning_preview_topic,
        )

        existing = _Row()
        existing.topic = "expiry_warning"
        agent_def = next(a for a in BUILTIN_AGENTS if a["slug"] == "expiry-day-positions-alert")

        _ae_sync_expiry_morning_preview_topic(existing, agent_def)

        assert existing.topic == "expiry_warning", (
            "the legacy, unrelated expiry-day-positions-alert agent must "
            "never be touched by this morning-preview-only migration"
        )

    def test_wiring_present_in_sync_existing_builtin(self):
        from backend.api.algo.agent_engine import _ae_sync_existing_builtin

        src = inspect.getsource(_ae_sync_existing_builtin)
        assert "_ae_sync_expiry_morning_preview_topic(existing, agent_def)" in src

    def test_code_topics_are_distinct_mcx_vs_nse_and_not_the_shared_one(self):
        """Guard against a future edit silently reverting this fix."""
        from backend.api.algo.agent_engine import BUILTIN_AGENTS

        mcx = next(a for a in BUILTIN_AGENTS if a["slug"] == "expiry-day-mcx-morning-preview")
        nse = next(a for a in BUILTIN_AGENTS if a["slug"] == "expiry-day-nse-morning-preview")
        assert mcx["topic"] == "expiry_warning_mcx_morning"
        assert nse["topic"] == "expiry_warning_nse_morning"
        assert mcx["topic"] != nse["topic"]
        assert mcx["topic"] != "expiry_warning"
        assert nse["topic"] != "expiry_warning"

    def test_no_other_active_builtin_agent_shares_the_bare_expiry_warning_topic(self):
        """Pin the investigation's own conclusion: after this fix, the
        only BUILTIN_AGENTS row still carrying the bare "expiry_warning"
        topic is the legacy, perpetually-inactive
        expiry-day-positions-alert — confirming the migration does not
        leave behind a different live collision."""
        from backend.api.algo.agent_engine import BUILTIN_AGENTS

        bare_topic_agents = [a for a in BUILTIN_AGENTS if a.get("topic") == "expiry_warning"]
        slugs = {a["slug"] for a in bare_topic_agents}
        assert slugs == {"expiry-day-positions-alert"}
        assert all(a.get("status") == "inactive" for a in bare_topic_agents)
