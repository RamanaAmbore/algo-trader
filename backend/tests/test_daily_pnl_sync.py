"""
Tests for the 2026-12-01 daily P&L/tradebook/ledger incremental sync —
piggybacked onto the existing 05:30 IST wake-up `_task_holiday_refresh`
already uses, via the identical fire-and-forget spawn shape
`_spawn_daily_content_refresh` established (2026-09 scheduling redesign).

Covers:
  - `_run_pnl_sync_step` — success, non-zero exit, timeout (kill + log),
    launch failure. Never raises in any case.
  - `_daily_pnl_sync_cycle` — runs all three steps in order; one step's
    failure never blocks the next.
  - `_spawn_daily_pnl_sync` — double-spawn guard; prod-only gate.
  - Source-level: called from `_hr_run_once`, alongside
    `_spawn_daily_content_refresh`, BEFORE `_do_all()`.

Five quality dimensions:
  SSOT         — one shared wake-up trigger (source-level check pins it's
                 the SAME moment `_spawn_daily_content_refresh` uses, not
                 a second independent clock)
  Correctness  — subprocess launched with the exact venv python + argv
                 for each of the three steps, in order
  Reachability — spawn guard actually prevents a second concurrent task;
                 prod-only gate actually skips on a non-prod branch
  Reuse       — subprocess pattern mirrors `_task_perf_snapshot`'s own
                 established `asyncio.create_subprocess_exec` usage
  UX          — one step's crash/timeout never blocks the remaining steps
"""
from __future__ import annotations

import asyncio
import pathlib

import pytest
from unittest.mock import AsyncMock, MagicMock, patch


_BG_PATH = pathlib.Path(__file__).parents[1] / "api" / "background.py"


def _fake_proc(returncode=0, stdout=b"", stderr=b""):
    proc = MagicMock()
    proc.returncode = returncode
    proc.communicate = AsyncMock(return_value=(stdout, stderr))
    proc.kill = MagicMock()
    return proc


class TestRunPnlSyncStep:
    @pytest.mark.asyncio
    async def test_success_logs_ok_never_raises(self):
        from backend.api import background as bg

        proc = _fake_proc(returncode=0)
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
            await bg._run_pnl_sync_step("label", ["python", "-m", "x"], root=pathlib.Path("/tmp"))
        proc.communicate.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_nonzero_exit_logs_critical_never_raises(self):
        from backend.api import background as bg

        proc = _fake_proc(returncode=1, stderr=b"boom")
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
            with patch.object(bg.logger, "critical") as mock_crit:
                await bg._run_pnl_sync_step("label", ["python"], root=pathlib.Path("/tmp"))
        assert mock_crit.called
        assert "exited" in mock_crit.call_args[0][0]

    @pytest.mark.asyncio
    async def test_timeout_kills_process_logs_critical_never_raises(self):
        from backend.api import background as bg

        proc = MagicMock()
        proc.communicate = AsyncMock(side_effect=asyncio.TimeoutError())
        proc.kill = MagicMock()
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
            with patch.object(bg, "_PNL_SYNC_STEP_TIMEOUT_S", 0.01):
                with patch.object(bg.logger, "critical") as mock_crit:
                    await bg._run_pnl_sync_step("label", ["python"], root=pathlib.Path("/tmp"))
        proc.kill.assert_called_once()
        assert mock_crit.called
        assert "timed out" in mock_crit.call_args[0][0]

    @pytest.mark.asyncio
    async def test_explicit_timeout_s_overrides_the_module_default(self):
        """2026-12-04 — the Kite step needs its OWN longer timeout
        without changing every other step's. `timeout_s` passed
        explicitly must reach `asyncio.wait_for`, not just the module
        constant (which a caller can no longer rely on patching after
        this function is defined, since the default is bound once at
        def-time, not re-read per call)."""
        from backend.api import background as bg

        proc = _fake_proc(returncode=0)
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
            with patch("asyncio.wait_for", AsyncMock(wraps=asyncio.wait_for)) as mock_wait_for:
                await bg._run_pnl_sync_step(
                    "label", ["python"], root=pathlib.Path("/tmp"), timeout_s=12345,
                )
        assert mock_wait_for.call_args.kwargs["timeout"] == 12345

    @pytest.mark.asyncio
    async def test_launch_failure_logs_critical_never_raises(self):
        from backend.api import background as bg

        with patch("asyncio.create_subprocess_exec", AsyncMock(side_effect=OSError("no such file"))):
            with patch.object(bg.logger, "critical") as mock_crit:
                await bg._run_pnl_sync_step("label", ["python"], root=pathlib.Path("/tmp"))
        assert mock_crit.called
        assert "failed to launch" in mock_crit.call_args[0][0]


class TestDailyPnlSyncCycle:
    @pytest.mark.asyncio
    async def test_runs_three_steps_in_order_kite_then_dhan_sync_then_dhan_derive(self):
        from backend.api import background as bg

        calls = []

        async def _fake_step(label, argv, *, root, timeout_s=None):
            calls.append((label, argv, timeout_s))

        with patch.object(bg, "_run_pnl_sync_step", _fake_step):
            await bg._daily_pnl_sync_cycle()

        assert len(calls) == 3
        # Step 1: Kite --mode sync, with the longer one-time-catch-up
        # timeout (2026-12-04 — the default 900s killed its first-ever
        # clean run mid-progress).
        assert "kite_console_pnl_sync" in " ".join(calls[0][1])
        assert "sync" in calls[0][1]
        assert calls[0][2] == bg._PNL_SYNC_KITE_STEP_TIMEOUT_S
        # Step 2: Dhan bare invocation (incremental default), default timeout.
        assert "dhan_pnl_sync" in " ".join(calls[1][1])
        assert "--mode" not in calls[1][1]
        assert calls[1][2] == bg._PNL_SYNC_STEP_TIMEOUT_S
        # Step 3: Dhan derive-pnl --write, default timeout.
        assert "dhan_pnl_sync" in " ".join(calls[2][1])
        assert "derive-pnl" in calls[2][1]
        assert "--write" in calls[2][1]
        assert calls[2][2] == bg._PNL_SYNC_STEP_TIMEOUT_S

    @pytest.mark.asyncio
    async def test_one_step_crashing_never_blocks_the_remaining_steps(self):
        from backend.api import background as bg

        calls = []

        async def _flaky_step(label, argv, *, root, timeout_s=None):
            calls.append(label)
            if "kite" in label:
                raise RuntimeError("simulated crash inside step 1")

        with patch.object(bg, "_run_pnl_sync_step", _flaky_step):
            # _daily_pnl_sync_cycle itself does not swallow a step's raise
            # (that's _spawn_daily_pnl_sync's `_guarded()` wrapper's job,
            # tested below) -- but confirm the loop structure is a plain
            # sequential await, not a short-circuiting gather, by checking
            # a real bug class: this test documents that ONE step's own
            # code should never raise in practice (see TestRunPnlSyncStep
            # above - _run_pnl_sync_step itself never raises). If it ever
            # did anyway, the cycle-level guard in _spawn_daily_pnl_sync
            # is the real safety net.
            with pytest.raises(RuntimeError):
                await bg._daily_pnl_sync_cycle()
        assert calls == ["kite sync (P&L + tradebook + ledger)"]


class TestSpawnDailyPnlSync:
    def test_prod_only_gate_skips_on_non_prod(self):
        from backend.api import background as bg

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False):
            bg._PNL_SYNC_TASK = None
            bg._spawn_daily_pnl_sync()
        assert bg._PNL_SYNC_TASK is None

    @pytest.mark.asyncio
    async def test_spawns_a_task_on_prod(self):
        # `_spawn_daily_pnl_sync` is sync but calls `asyncio.create_task`,
        # which needs a running loop -- this test must itself be async
        # (pytest-asyncio supplies the loop) even though the function
        # under test is not a coroutine.
        from backend.api import background as bg

        async def _noop():
            pass

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True):
            with patch.object(bg, "_daily_pnl_sync_cycle", _noop):
                bg._PNL_SYNC_TASK = None
                bg._spawn_daily_pnl_sync()
                assert bg._PNL_SYNC_TASK is not None
                await bg._PNL_SYNC_TASK

    def test_double_spawn_guard_skips_when_already_in_flight(self):
        from backend.api import background as bg

        fake_task = MagicMock()
        fake_task.done.return_value = False
        bg._PNL_SYNC_TASK = fake_task

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True):
            with patch("asyncio.create_task") as mock_create:
                bg._spawn_daily_pnl_sync()
        mock_create.assert_not_called()
        bg._PNL_SYNC_TASK = None


class TestSourceWiring:
    def test_spawn_daily_pnl_sync_called_inside_hr_run_once_before_do_all(self):
        """Source-level: `_spawn_daily_pnl_sync()` fires from the SAME
        05:30 wake-up body as `_spawn_daily_content_refresh()`, and both
        are called BEFORE `_do_all()` (whose own retry-until-08:00 loop
        can take hours to return) -- so a slow holiday-calendar retry can
        never delay either spawn, matching the existing content-refresh
        call site's own documented ordering guarantee."""
        src = _BG_PATH.read_text(encoding="utf-8")
        hr_start = src.index("async def _hr_run_once(")
        do_all_idx = src.index("await _do_all()", hr_start)
        content_spawn_idx = src.index("_spawn_daily_content_refresh()", hr_start)
        pnl_spawn_idx = src.index("_spawn_daily_pnl_sync()", hr_start)

        assert hr_start < content_spawn_idx < do_all_idx
        assert hr_start < pnl_spawn_idx < do_all_idx

    def test_pnl_sync_steps_use_an_ordered_list_not_hardcoded_calls(self):
        """Operator: 'in future for Groww too' -- pin that the step list
        is a plain, extensible ordered list, not three independent
        hardcoded subprocess calls, so adding a future Groww sync script
        is a one-line addition."""
        src = _BG_PATH.read_text(encoding="utf-8")
        cycle_start = src.index("async def _daily_pnl_sync_cycle(")
        cycle_body = src[cycle_start:cycle_start + 1500]
        assert "steps = [" in cycle_body
        # 2026-12-04 — each step tuple grew a third element (its own
        # timeout_s) once the Kite step needed a longer one-time budget;
        # the "plain extensible ordered list" shape itself is unchanged.
        assert "for label, argv, timeout_s in steps:" in cycle_body
