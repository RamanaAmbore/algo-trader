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
