"""
Sprint 1 (D4) — second, independent branch-detection signal.

`backend/shared/helpers/utils.py`'s `deploy_branch` YAML scalar is committed
as "main" on every branch; it only reads "dev" on the dev box because of an
UNCOMMITTED server-side `sed` patch in `webhook/deploy.sh:188-191`. If that
patch is ever lost, a naive YAML-only read would make dev silently believe
it's prod — real DB, real broker connection.

This file covers the new second signal (`_branch_from_env`,
`_branch_from_install_path`), the pure resolution function
(`_compute_deploy_branch`), the fail-closed wrapper (`resolve_deploy_branch`,
OD-3: a confirmed mismatch logs CRITICAL + stderr and RAISES rather than
booting in a silently-degraded mode), and that every rerouted call site
(`is_engine_idle`, `sim/driver.assert_enabled`, `events.dispatch`'s branch
tag, `execution.py`/`live.py`'s `branch` fields, `database.py`'s DB-name
choice) reads the SAME resolved value instead of its own independent read
of `config.get("deploy_branch")`.

Visible criterion note (see this file's `TestVisibleCriterionRoutesReadResolvedValue`):
OD-3 means a genuine, CONFIRMED mismatch never reaches a running route — the
process refuses to boot before any request can be served. So "the route
returns 'dev' on a mismatch" is demonstrated here as "the route reads the
resolved SSOT (`resolved_deploy_branch()`/`_RESOLVED_DEPLOY_BRANCH`), not a
live re-read of the YAML" — proven by directly setting the resolved value
(as it would be set by a successful, non-mismatched resolution) and
confirming the route reflects it even while the raw YAML dict disagrees.
The mismatch-triggers-a-raise behavior itself is proven separately, against
`resolve_deploy_branch()` directly.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import yaml
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import backend.shared.helpers.utils as u

_REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_inactive_driver():
    drv = MagicMock()
    drv.active = False
    return drv


# ---------------------------------------------------------------------------
# _branch_from_env
# ---------------------------------------------------------------------------

class TestBranchFromEnv:
    def test_unset_returns_none(self, monkeypatch):
        monkeypatch.delenv("RAMBOQ_BRANCH", raising=False)
        assert u._branch_from_env() is None

    def test_empty_string_returns_none(self, monkeypatch):
        monkeypatch.setenv("RAMBOQ_BRANCH", "")
        assert u._branch_from_env() is None

    def test_set_returns_value(self, monkeypatch):
        monkeypatch.setenv("RAMBOQ_BRANCH", "dev")
        assert u._branch_from_env() == "dev"

        monkeypatch.setenv("RAMBOQ_BRANCH", "main")
        assert u._branch_from_env() == "main"


# ---------------------------------------------------------------------------
# _branch_from_install_path
# ---------------------------------------------------------------------------

class TestBranchFromInstallPath:
    def test_no_match_returns_none(self, monkeypatch):
        """Local checkout / CI / test sandbox — neither canonical root
        matches — is 'no signal', never a vote for either branch."""
        monkeypatch.setattr(u, "_REPO_ROOT", Path("/Users/someone/projects/ramboq"))
        assert u._branch_from_install_path() is None

    def test_dev_root_matches(self, monkeypatch):
        monkeypatch.setattr(u, "_REPO_ROOT", Path("/opt/ramboq_dev"))
        assert u._branch_from_install_path() == "dev"

    def test_prod_root_matches(self, monkeypatch):
        monkeypatch.setattr(u, "_REPO_ROOT", Path("/opt/ramboq"))
        assert u._branch_from_install_path() == "main"

    def test_dev_root_checked_before_prod_root(self, monkeypatch):
        """`/opt/ramboq_dev` is not a sub-path of `/opt/ramboq`, but the dev
        check must run first regardless — this pins that ordering."""
        monkeypatch.setattr(u, "_REPO_ROOT", Path("/opt/ramboq_dev/nested/path"))
        assert u._branch_from_install_path() == "dev"

    def test_nested_under_prod_root_matches(self, monkeypatch):
        monkeypatch.setattr(u, "_REPO_ROOT", Path("/opt/ramboq/nested/path"))
        assert u._branch_from_install_path() == "main"

    def test_sibling_prefix_does_not_false_positive(self, monkeypatch):
        """A naive string .startswith('/opt/ramboq') would wrongly match
        '/opt/ramboqsomethingelse'. Path.relative_to must not."""
        monkeypatch.setattr(u, "_REPO_ROOT", Path("/opt/ramboqsomethingelse"))
        assert u._branch_from_install_path() is None


# ---------------------------------------------------------------------------
# _compute_deploy_branch — pure function
# ---------------------------------------------------------------------------

class TestComputeDeployBranchPure:
    def test_no_signal_trusts_yaml_verbatim(self):
        resolved, mismatch = u._compute_deploy_branch("main", None)
        assert (resolved, mismatch) == ("main", False)

        resolved, mismatch = u._compute_deploy_branch("dev", None)
        assert (resolved, mismatch) == ("dev", False)

        resolved, mismatch = u._compute_deploy_branch("workshop", None)
        assert (resolved, mismatch) == ("workshop", False)

    def test_signal_agrees_on_dev_keeps_yaml_string(self):
        resolved, mismatch = u._compute_deploy_branch("dev", "dev")
        assert (resolved, mismatch) == ("dev", False)

    def test_signal_agrees_on_main_keeps_yaml_string(self):
        resolved, mismatch = u._compute_deploy_branch("main", "main")
        assert (resolved, mismatch) == ("main", False)

    def test_signal_agrees_non_main_yaml_string_preserved(self):
        """A non-'main' branch name (e.g. 'workshop') still counts as
        'not main', so it agrees with a 'dev' signal — the exact string is
        preserved, not normalized to 'dev'."""
        resolved, mismatch = u._compute_deploy_branch("workshop", "dev")
        assert (resolved, mismatch) == ("workshop", False)

    def test_dev_signal_main_yaml_disagrees(self):
        resolved, mismatch = u._compute_deploy_branch("main", "dev")
        assert mismatch is True
        assert resolved == "dev"

    def test_main_signal_dev_yaml_disagrees(self):
        resolved, mismatch = u._compute_deploy_branch("dev", "main")
        assert mismatch is True
        assert resolved == "main"


# ---------------------------------------------------------------------------
# resolve_deploy_branch — fail-closed wrapper (OD-3)
# ---------------------------------------------------------------------------

class TestResolveDeployBranchWrapper:
    def test_no_signal_resolves_from_yaml_byte_identical(self, monkeypatch, caplog):
        """No env var, no install-path match — resolves from the YAML
        alone, with no CRITICAL log and no raise. Byte-identical to the
        pre-change behavior."""
        monkeypatch.setattr(u, "_branch_from_env", lambda: None)
        monkeypatch.setattr(u, "_branch_from_install_path", lambda: None)
        monkeypatch.setattr(u, "config", {"deploy_branch": "main"})

        # `utils.logger` is queue-backed with propagate=False, so caplog
        # (root-logger-only) can't see it — patch `.critical` directly.
        critical_calls = []
        monkeypatch.setattr(u.logger, "critical", lambda msg, *a, **k: critical_calls.append(msg))

        result = u.resolve_deploy_branch()

        assert result == "main"
        assert critical_calls == []

    def test_install_path_dev_yaml_dev_agree_no_critical(self, monkeypatch, caplog):
        monkeypatch.setattr(u, "_branch_from_env", lambda: None)
        monkeypatch.setattr(u, "_branch_from_install_path", lambda: "dev")
        monkeypatch.setattr(u, "config", {"deploy_branch": "dev"})

        critical_calls = []
        monkeypatch.setattr(u.logger, "critical", lambda msg, *a, **k: critical_calls.append(msg))

        result = u.resolve_deploy_branch()

        assert result == "dev"
        assert critical_calls == []

    def test_install_path_main_yaml_main_agree_no_critical(self, monkeypatch, caplog):
        monkeypatch.setattr(u, "_branch_from_env", lambda: None)
        monkeypatch.setattr(u, "_branch_from_install_path", lambda: "main")
        monkeypatch.setattr(u, "config", {"deploy_branch": "main"})

        critical_calls = []
        monkeypatch.setattr(u.logger, "critical", lambda msg, *a, **k: critical_calls.append(msg))

        result = u.resolve_deploy_branch()

        assert result == "main"
        assert critical_calls == []

    def test_install_path_dev_yaml_main_disagrees_logs_and_raises(self, monkeypatch, caplog, capsys):
        """The core scenario this sprint exists to catch: the server-side
        sed patch was lost, so the committed YAML still says 'main' while
        the real install path says this is the dev box. Must log CRITICAL,
        print to stderr, and refuse to boot (raise), never silently
        fall back to 'dev' and continue."""
        monkeypatch.setattr(u, "_branch_from_env", lambda: None)
        monkeypatch.setattr(u, "_branch_from_install_path", lambda: "dev")
        monkeypatch.setattr(u, "config", {"deploy_branch": "main"})

        # `utils.logger` is built via ramboq_logger's async queue-based
        # get_logger(), which sets propagate=False — caplog (which hooks
        # the root logger) never sees it. Patch `.critical` directly
        # instead, the same pattern used elsewhere in this suite for
        # queue-backed loggers (e.g. events.logger in test_alert_golden.py).
        critical_calls = []
        monkeypatch.setattr(u.logger, "critical", lambda msg, *a, **k: critical_calls.append(msg))

        with pytest.raises(RuntimeError, match=r"\[BRANCH-MISMATCH\]"):
            u.resolve_deploy_branch()

        assert any("BRANCH-MISMATCH" in msg for msg in critical_calls)
        captured = capsys.readouterr()
        assert "BRANCH-MISMATCH" in captured.err
        assert "yaml='main'" in captured.err
        assert "signal='dev'" in captured.err

    def test_install_path_main_yaml_dev_disagrees_logs_and_raises(self, monkeypatch, caplog, capsys):
        """Same disagreement, other direction: install path says prod,
        committed YAML says dev."""
        monkeypatch.setattr(u, "_branch_from_env", lambda: None)
        monkeypatch.setattr(u, "_branch_from_install_path", lambda: "main")
        monkeypatch.setattr(u, "config", {"deploy_branch": "dev"})

        critical_calls = []
        monkeypatch.setattr(u.logger, "critical", lambda msg, *a, **k: critical_calls.append(msg))

        with pytest.raises(RuntimeError, match=r"\[BRANCH-MISMATCH\]"):
            u.resolve_deploy_branch()

        assert any("BRANCH-MISMATCH" in msg for msg in critical_calls)
        captured = capsys.readouterr()
        assert "BRANCH-MISMATCH" in captured.err
        assert "yaml='dev'" in captured.err
        assert "signal='main'" in captured.err

    def test_env_var_wins_as_signal_over_install_path(self, monkeypatch):
        """RAMBOQ_BRANCH takes priority over the install-path signal when
        both are present. Here the install path would suggest 'main' but
        the env var says 'dev' and agrees with the YAML — proving env was
        actually used (if the path signal had won instead, this would
        incorrectly report a mismatch against the 'dev' YAML)."""
        monkeypatch.setattr(u, "_branch_from_env", lambda: "dev")
        monkeypatch.setattr(u, "_branch_from_install_path", lambda: "main")
        monkeypatch.setattr(u, "config", {"deploy_branch": "dev"})

        result = u.resolve_deploy_branch()
        assert result == "dev"

    def test_env_var_signal_disagreeing_with_yaml_raises(self, monkeypatch, caplog, capsys):
        """RAMBOQ_BRANCH=dev while the install path would suggest 'main'
        AND the YAML says 'main' — env wins as the signal, and it
        disagrees with the YAML, so this is the same CRITICAL+raise
        behavior as the install-path-sourced mismatch."""
        monkeypatch.setattr(u, "_branch_from_env", lambda: "dev")
        monkeypatch.setattr(u, "_branch_from_install_path", lambda: "main")
        monkeypatch.setattr(u, "config", {"deploy_branch": "main"})

        with caplog.at_level(logging.CRITICAL):
            with pytest.raises(RuntimeError, match=r"\[BRANCH-MISMATCH\]"):
                u.resolve_deploy_branch()

        captured = capsys.readouterr()
        assert "BRANCH-MISMATCH" in captured.err


# ---------------------------------------------------------------------------
# resolved_deploy_branch() accessor + is_prod_branch()
# ---------------------------------------------------------------------------

class TestResolvedAccessorAndIsProdBranch:
    def test_accessor_reads_live_module_global_not_a_copy(self, monkeypatch):
        """resolved_deploy_branch() must read the module-level global at
        CALL time, not return a value captured at import time — otherwise
        test monkeypatching (and a future env-driven override) would be
        invisible to it."""
        monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "dev")
        assert u.resolved_deploy_branch() == "dev"

        monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "main")
        assert u.resolved_deploy_branch() == "main"

    def test_is_prod_branch_reads_resolved_value(self, monkeypatch):
        monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "main")
        assert u.is_prod_branch() is True

        monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "dev")
        assert u.is_prod_branch() is False

    def test_is_prod_branch_no_longer_reacts_to_live_config_mutation(self, monkeypatch):
        """Cheap-read-of-cache design (D4): once resolved, is_prod_branch()
        must NOT re-derive from a live `config` dict mutation within the
        same process — that's the whole point of caching it once at
        import. (Tests that need a different branch must patch
        `_RESOLVED_DEPLOY_BRANCH` directly, as above.)"""
        monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "main")
        monkeypatch.setattr(u, "config", {"deploy_branch": "dev"})
        assert u.is_prod_branch() is True  # unaffected by the config mutation


# ---------------------------------------------------------------------------
# is_engine_idle() routed through the resolved value
# ---------------------------------------------------------------------------

class TestIsEngineIdleRoutedThroughResolvedValue:
    def test_main_always_false(self, monkeypatch):
        monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "main")
        # Even if settings/drivers would otherwise say "idle", main always
        # wins immediately — the early-return branch.
        assert u.is_engine_idle() is False

    def test_dev_checks_drivers_and_settings(self, monkeypatch):
        monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "dev")
        with patch("backend.api.algo.sim.driver.get_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False):
            assert u.is_engine_idle() is True

        with patch("backend.api.algo.sim.driver.get_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.shared.helpers.settings.get_bool", return_value=True):
            assert u.is_engine_idle() is False


# ---------------------------------------------------------------------------
# sim/driver.py:assert_enabled() reads the SAME resolved value
# ---------------------------------------------------------------------------

class TestSimDriverAssertEnabledReflectsResolvedValue:
    def test_error_message_branch_reflects_resolved_dev(self, monkeypatch):
        from backend.api.algo.sim import driver as sim_driver

        monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "dev")
        with patch("backend.shared.helpers.utils.is_enabled", return_value=False):
            with pytest.raises(sim_driver.SimGuardError) as exc_info:
                sim_driver.assert_enabled()
        assert "branch: dev" in str(exc_info.value)
        assert "cap_in_dev.simulator" in str(exc_info.value)

    def test_error_message_branch_reflects_resolved_main(self, monkeypatch):
        from backend.api.algo.sim import driver as sim_driver

        monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "main")
        with patch("backend.shared.helpers.utils.is_enabled", return_value=False):
            with pytest.raises(sim_driver.SimGuardError) as exc_info:
                sim_driver.assert_enabled()
        assert "branch: main" in str(exc_info.value)
        assert "cap_in_prod.simulator" in str(exc_info.value)


# ---------------------------------------------------------------------------
# events.py:dispatch()'s branch tag reads the SAME resolved value
# ---------------------------------------------------------------------------

class TestEventsDispatchBranchTagReflectsResolvedValue:
    @pytest.mark.asyncio
    async def test_branch_tag_present_on_resolved_dev(self, monkeypatch):
        from backend.api.algo import events
        from types import SimpleNamespace

        monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "dev")
        monkeypatch.setattr(events, "is_enabled", lambda cap: True)
        monkeypatch.setattr(events, "_log_event", AsyncMock())

        info_calls = []
        monkeypatch.setattr(events.logger, "info", lambda msg, **kw: info_calls.append(kw.get("extra")))

        agent = SimpleNamespace(
            id=1, name="Test Agent", slug="test-agent", tier="critical",
            events=[{"channel": "telegram", "enabled": True}],
        )
        eval_result = events.EvalResult(triggered=True, condition_text="x < 0", detail={})
        await events.dispatch(agent, eval_result, sim_mode=False)

        assert len(info_calls) == 1
        # The branch tag is folded into the shared message body.
        body = info_calls[0].get("message") or info_calls[0].get("body") or str(info_calls[0])
        # Resolved to a non-main branch — the tag must be present somewhere
        # in the record (message/body keys vary by version; check the whole
        # extra dict serialised).
        assert "[dev]" in str(info_calls[0])

    @pytest.mark.asyncio
    async def test_branch_tag_absent_on_resolved_main(self, monkeypatch):
        from backend.api.algo import events
        from types import SimpleNamespace

        monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "main")
        monkeypatch.setattr(events, "is_enabled", lambda cap: True)
        monkeypatch.setattr(events, "_log_event", AsyncMock())

        info_calls = []
        monkeypatch.setattr(events.logger, "info", lambda msg, **kw: info_calls.append(kw.get("extra")))

        agent = SimpleNamespace(
            id=1, name="Test Agent", slug="test-agent", tier="critical",
            events=[{"channel": "telegram", "enabled": True}],
        )
        eval_result = events.EvalResult(triggered=True, condition_text="x < 0", detail={})
        await events.dispatch(agent, eval_result, sim_mode=False)

        assert len(info_calls) == 1
        assert "[dev]" not in str(info_calls[0])


# ---------------------------------------------------------------------------
# Visible criterion — execution.py / live.py routes report the resolved value
# ---------------------------------------------------------------------------

class TestVisibleCriterionRoutesReadResolvedValue:
    """
    Per OD-3, a genuinely CONFIRMED branch mismatch never reaches a running
    route — the process refuses to boot first. So the "route returns 'dev'
    on a mismatch" criterion is demonstrated here as: the route's `branch`
    field tracks `resolved_deploy_branch()` (the SSOT), never a live
    re-read of the raw YAML dict — proven by making the two disagree and
    confirming the route follows the resolved value, not the YAML.
    """

    @pytest.mark.asyncio
    async def test_execution_mode_route_branch_field_follows_resolved_value(self, monkeypatch):
        from backend.api.routes.execution import ExecutionController

        # The raw YAML says "main"; the resolved SSOT (as it would be after
        # a real, successful — non-mismatched — resolution on the dev box)
        # says "dev". The route must report "dev".
        monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
        monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "dev")

        controller = ExecutionController.__new__(ExecutionController)
        get_mode_fn = ExecutionController.get_mode.fn

        with patch("backend.api.routes.execution._get_current_mode", return_value="paper"):
            resp = await get_mode_fn(controller)

        assert resp.branch == "dev"
        assert resp.allowed_modes == ["idle", "paper", "sim", "replay"]

    @pytest.mark.asyncio
    async def test_live_status_route_branch_field_follows_resolved_value(self, monkeypatch):
        from backend.api.routes.live import LiveController

        monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
        monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "dev")

        controller = LiveController.__new__(LiveController)
        status_fn = LiveController.status.fn

        with patch("backend.shared.helpers.settings.get_bool", return_value=False):
            resp = await status_fn(controller)

        assert resp.branch == "dev"
        assert resp.enabled is False
        assert resp.effective_mode == "DEV (paper-forced)"

    @pytest.mark.asyncio
    async def test_execution_mode_route_branch_field_follows_resolved_main(self, monkeypatch):
        """Opposite direction: raw YAML says 'dev', resolved SSOT says
        'main' — the route must report 'main', not the raw YAML value."""
        from backend.api.routes.execution import ExecutionController

        monkeypatch.setattr(u, "config", {"deploy_branch": "dev"})
        monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "main")

        controller = ExecutionController.__new__(ExecutionController)
        get_mode_fn = ExecutionController.get_mode.fn

        with patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.api.algo.sim.driver.get_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False):
            resp = await get_mode_fn(controller)

        assert resp.branch == "main"
        assert resp.allowed_modes == ["paper", "live", "shadow", "sim", "replay"]


# ---------------------------------------------------------------------------
# Import-time raise in a REAL subprocess — proves the process actually
# refuses to boot, not just that the function raises when called in-process
# (every test above imports `utils` once per test session, so none of them
# alone proves the module-level `_RESOLVED_DEPLOY_BRANCH = resolve_deploy_branch()`
# line genuinely aborts a fresh process on a real import).
# ---------------------------------------------------------------------------

def _committed_yaml_deploy_branch() -> str:
    """Read the real, on-disk, committed `deploy_branch` value — never
    hardcode "main" here, since this suite must keep working on a branch
    where that value is something else."""
    cfg_path = _REPO_ROOT / "backend" / "config" / "backend_config.yaml"
    with open(cfg_path, "r", encoding="utf-8", errors="ignore") as f:
        cfg = yaml.safe_load(f)
    return cfg.get("deploy_branch", "main")


class TestImportTimeRaiseInRealSubprocess:
    """Spawns a real, separate Python process (never mutates the real
    `backend_config.yaml` on disk — shared with other concurrent work on
    this tree) and sets `RAMBOQ_BRANCH` to agree or disagree with whatever
    that file's committed `deploy_branch` value actually is."""

    def _run(self, module: str, ramboq_branch: str) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["RAMBOQ_BRANCH"] = ramboq_branch
        # Never pytest-related env leaking in (PYTEST_RUNNING etc. don't
        # affect this import path, but keep the subprocess env minimal and
        # explicit about the one var under test).
        return subprocess.run(
            [sys.executable, "-c", f"import {module}"],
            cwd=str(_REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_mismatched_env_refuses_to_boot_database_module(self):
        """RAMBOQ_BRANCH disagrees with the committed YAML — a real,
        separate process must exit non-zero, never reach the DB-name log
        line (proving the raise happens before `_build_url()` builds
        anything), and print the mismatch to stderr."""
        yaml_branch = _committed_yaml_deploy_branch()
        mismatched = "dev" if yaml_branch == "main" else "main"

        result = self._run("backend.api.database", mismatched)

        assert result.returncode != 0
        assert "[BRANCH-MISMATCH]" in result.stderr
        assert "RuntimeError" in result.stderr
        assert "Database: PostgreSQL" not in result.stdout
        assert "Database: PostgreSQL" not in result.stderr

    def test_matching_env_boots_database_module_cleanly(self):
        """Control: when RAMBOQ_BRANCH agrees with the committed YAML, the
        same import must succeed (exit 0), with no mismatch text anywhere
        in stderr."""
        yaml_branch = _committed_yaml_deploy_branch()
        matching = yaml_branch if yaml_branch in ("main", "dev") else "main"
        # If the committed value is itself neither "main" nor "dev" (e.g. a
        # feature-branch checkout), both are "not main" and agree — use the
        # literal value so _compute_deploy_branch sees a real agreement.
        matching = yaml_branch

        result = self._run("backend.api.database", matching)

        assert result.returncode == 0, (
            f"stdout={result.stdout!r} stderr={result.stderr!r}"
        )
        assert "[BRANCH-MISMATCH]" not in result.stderr
        assert "RuntimeError" not in result.stderr

    def test_critical_formatted_log_line_reaches_subprocess_stderr(self):
        """Beyond the bare `print()`, the formatted `- CRITICAL -` logger
        line must also land in stderr for a real subprocess — this is the
        channel an operator / systemd journal / `api_error_file` tee
        actually sees on a real server, not just pytest's own caplog
        machinery (which can't observe this queue-backed, propagate=False
        logger at all — see the in-process tests above)."""
        yaml_branch = _committed_yaml_deploy_branch()
        mismatched = "dev" if yaml_branch == "main" else "main"

        result = self._run("backend.api.database", mismatched)

        assert "CRITICAL" in result.stderr
        assert "backend.shared.helpers.utils" in result.stderr

    def test_mismatched_env_refuses_to_boot_app_module(self):
        """The literal "imported during app startup" case: `backend.api.app`
        is the real Litestar app module every deploy ultimately imports."""
        yaml_branch = _committed_yaml_deploy_branch()
        mismatched = "dev" if yaml_branch == "main" else "main"

        result = self._run("backend.api.app", mismatched)

        assert result.returncode != 0
        assert "[BRANCH-MISMATCH]" in result.stderr

    def test_matching_env_boots_app_module_cleanly(self):
        """Control for the app-module case."""
        yaml_branch = _committed_yaml_deploy_branch()

        result = self._run("backend.api.app", yaml_branch)

        assert result.returncode == 0, (
            f"stdout={result.stdout!r} stderr={result.stderr!r}"
        )
        assert "[BRANCH-MISMATCH]" not in result.stderr
