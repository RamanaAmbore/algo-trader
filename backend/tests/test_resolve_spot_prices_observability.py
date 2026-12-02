"""`_resolve_spot_prices()` observability logging (2026-12-01) —
purely additive INFO-level logging on two previously-silent branches
(no F&O underlyings resolved; broker.ltp() call failed), so a NavStrip
"Theoretical Day P&L" slot stuck on "—" with real F&O positions held is
diagnosable from prod logs alone (`grep "\\[SPOT-PRICES\\]"`), since
DEBUG never reaches the prod log file's INFO floor.

`backend.api.background.logger` has `propagate=False` (see
`ramboq_logger.get_logger`'s own docstring), so `caplog` never sees it —
patch the logger method directly instead, same pattern
`test_actions_agent_kind_context.py` uses for `emit_log`'s own
log-line assertions.
"""
from __future__ import annotations

from unittest.mock import patch

import pandas as pd
import pytest

from backend.api import background as bg


class TestNoUnderlyingsResolvedLogsAtInfo:
    def test_pure_equity_book_logs_the_reason(self, monkeypatch):
        lines = []
        monkeypatch.setattr(
            bg.logger, "info", lambda *a, **k: lines.append((a, k)),
        )
        df_positions = pd.DataFrame([
            {"tradingsymbol": "RELIANCE"},
            {"tradingsymbol": "TCS"},
        ])
        out = bg._resolve_spot_prices(df_positions)
        assert out == {}
        assert any(
            "[SPOT-PRICES]" in a[0] and "no F&O underlyings resolved" in a[0]
            for a, _k in lines
        )

    def test_empty_df_does_not_log_this_branch(self, monkeypatch):
        """The EARLIER early-return (empty/no-tradingsymbol-column df) is
        a distinct, unrelated branch — this test pins that it does NOT
        also fire the 'no F&O underlyings resolved' log line."""
        lines = []
        monkeypatch.setattr(
            bg.logger, "info", lambda *a, **k: lines.append((a, k)),
        )
        out = bg._resolve_spot_prices(pd.DataFrame())
        assert out == {}
        assert not any("no F&O underlyings resolved" in a[0] for a, _k in lines)


class TestBrokerLtpFailureLogsAtInfo:
    def test_broker_failure_logs_at_info_not_debug(self, monkeypatch):
        lines = []
        monkeypatch.setattr(
            bg.logger, "info", lambda *a, **k: lines.append((a, k)),
        )
        df_positions = pd.DataFrame([{"tradingsymbol": "CRUDEOIL26DECFUT"}])

        class _BoomBroker:
            def ltp(self, *_a, **_k):
                raise RuntimeError("broker outage")

        with patch(
            "backend.brokers.registry.get_market_data_broker",
            return_value=_BoomBroker(),
        ):
            out = bg._resolve_spot_prices(df_positions)
        assert out == {}
        assert any(
            "[SPOT-PRICES]" in a[0] and "broker.ltp failed" in a[0]
            for a, _k in lines
        )
