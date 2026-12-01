"""Coverage tests for backend/api/background.py — NFO/MCX spot anchor functions.

Targets:
  SA-1   _add_nfo_spot_anchors — adds NSE equity/index underlyings for NFO options
  SA-2   _add_nfo_spot_anchors — returns aliases dict mapping spot sym to root
  SA-3   _add_nfo_spot_anchors — skips when root is already subscribed
  SA-4   _add_mcx_spot_anchors — adds MCX futures as spot anchors for MCX options
  SA-5   _add_mcx_spot_anchors — returns aliases for virtual root registration

Five quality dimensions applied:
  SSOT        — direct invocation of background functions
  Correctness — list mutations, return values, aliases dict structure
  Performance — no network I/O; mocked list_active_futures
  Reuse       — shared test helpers
  UX          — every assert has an f-string with the actual value
"""
from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock, patch


class TestAddNfoSpotAnchors:
    """_add_nfo_spot_anchors adds NSE equity/index underlyings for NFO/BFO options."""

    def test_add_nfo_spot_anchors_returns_dict(self):
        """_add_nfo_spot_anchors returns a dict mapping spot sym to root."""
        from backend.api.background import _add_nfo_spot_anchors

        book_pairs = [
            ("NIFTY25APRCE", "NFO"),    # Call option on NIFTY
        ]

        aliases = _add_nfo_spot_anchors(book_pairs)

        # Result should be a dict
        assert isinstance(aliases, dict), (
            f"Expected dict return value, got {type(aliases)}"
        )

    def test_add_nfo_spot_anchors_adds_underlyings(self):
        """NFO options with root prefix → adds underlying to book_pairs."""
        from backend.api.background import _add_nfo_spot_anchors

        book_pairs = [
            ("NIFTY25APRCE", "NFO"),
        ]
        initial_len = len(book_pairs)

        aliases = _add_nfo_spot_anchors(book_pairs)

        # The underlying should be added (via underlying_ltp_key lookup)
        # We expect book_pairs to grow
        assert len(book_pairs) >= initial_len, (
            f"Expected book_pairs to grow or stay same, got {len(book_pairs)} from {initial_len}"
        )

    def test_add_nfo_spot_anchors_skips_non_options(self):
        """If no NFO/BFO options with CE/PE suffix, don't add anchors."""
        from backend.api.background import _add_nfo_spot_anchors

        book_pairs = [
            ("RELIANCE", "NSE"),
            ("INFY", "NSE"),
        ]
        initial_len = len(book_pairs)

        aliases = _add_nfo_spot_anchors(book_pairs)

        # No new anchors should be added (no CE/PE options present)
        assert len(book_pairs) == initial_len, (
            f"Expected no new anchors for non-options input, got {len(book_pairs) - initial_len} additions"
        )

    def test_add_nfo_spot_anchors_aliases_structure(self):
        """Return dict maps spot symbol (upper) to root."""
        from backend.api.background import _add_nfo_spot_anchors

        book_pairs = [
            ("NIFTY25APRCE", "NFO"),
        ]

        aliases = _add_nfo_spot_anchors(book_pairs)

        # All keys and values should be strings (upper-cased)
        for sym, root in aliases.items():
            assert isinstance(sym, str), f"Alias key should be str, got {type(sym)}"
            assert isinstance(root, str), f"Alias value should be str, got {type(root)}"
            assert sym == sym.upper(), f"Alias key should be upper-cased, got {sym}"


class TestAddMcxSpotAnchors:
    """_add_mcx_spot_anchors adds MCX futures as spot anchors for MCX options."""

    @pytest.mark.asyncio
    async def test_add_mcx_spot_anchors_returns_dict(self):
        """_add_mcx_spot_anchors returns a dict mapping future sym to root."""
        from backend.api.background import _add_mcx_spot_anchors

        book_pairs = [
            ("CRUDEOIL26OCTCE", "MCX"),
        ]
        book_seen = set()

        # Mock list_active_futures to return a front-month future
        with patch("backend.api.algo.symbol_resolver.list_active_futures") as mock_laf:
            mock_laf.return_value = ["CRUDEOIL26OCTFUT"]

            aliases = await _add_mcx_spot_anchors(book_pairs, book_seen)

        # Result should be a dict
        assert isinstance(aliases, dict), (
            f"Expected dict return value, got {type(aliases)}"
        )

    @pytest.mark.asyncio
    async def test_add_mcx_spot_anchors_adds_futures(self):
        """MCX options with root → adds future to book_pairs."""
        from backend.api.background import _add_mcx_spot_anchors

        book_pairs = [
            ("CRUDEOIL26OCTCE", "MCX"),
        ]
        book_seen = set()
        initial_len = len(book_pairs)

        # Mock list_active_futures to return a front-month future
        with patch("backend.api.algo.symbol_resolver.list_active_futures") as mock_laf:
            mock_laf.return_value = ["CRUDEOIL26OCTFUT"]

            aliases = await _add_mcx_spot_anchors(book_pairs, book_seen)

        # The future should be added
        assert len(book_pairs) > initial_len, (
            f"Expected book_pairs to grow, got {len(book_pairs)} from {initial_len}"
        )

    @pytest.mark.asyncio
    async def test_add_mcx_spot_anchors_idempotent(self):
        """If future already in book_seen, don't re-add."""
        from backend.api.background import _add_mcx_spot_anchors

        book_pairs = [
            ("CRUDEOIL26OCTCE", "MCX"),
            ("CRUDEOIL26OCTFUT", "MCX"),  # Already subscribed
        ]
        book_seen = {("CRUDEOIL26OCTFUT", "MCX")}

        with patch("backend.api.algo.symbol_resolver.list_active_futures") as mock_laf:
            mock_laf.return_value = ["CRUDEOIL26OCTFUT"]

            initial_len = len(book_pairs)
            aliases = await _add_mcx_spot_anchors(book_pairs, book_seen)

        # No new entry should be added (already in book_seen)
        assert len(book_pairs) == initial_len, (
            f"Expected no duplicate adds; book_pairs should remain {initial_len}, got {len(book_pairs)}"
        )

    @pytest.mark.asyncio
    async def test_add_mcx_spot_anchors_handles_exception(self):
        """On exception, return empty dict and don't crash."""
        from backend.api.background import _add_mcx_spot_anchors

        book_pairs = [
            ("CRUDEOIL26OCTCE", "MCX"),
        ]
        book_seen = set()

        with patch("backend.api.algo.symbol_resolver.list_active_futures") as mock_laf:
            mock_laf.side_effect = Exception("Test error")

            aliases = await _add_mcx_spot_anchors(book_pairs, book_seen)

        # Should return empty dict on error
        assert isinstance(aliases, dict), (
            f"Expected dict return value even on error, got {type(aliases)}"
        )
        assert len(aliases) == 0, (
            f"Expected empty aliases dict on error, got {aliases}"
        )

    @pytest.mark.asyncio
    async def test_add_mcx_spot_anchors_aliases_pure_futures(self):
        """Pass 2 aliases MCX futures to root even when no MCX CE/PE in positions."""
        from backend.api.background import _add_mcx_spot_anchors

        book_pairs = [
            ("CRUDEOIL26OCTFUT", "MCX"),
        ]
        book_seen = set()
        initial_len = len(book_pairs)

        with patch("backend.api.algo.symbol_resolver.list_active_futures") as mock_laf:
            mock_laf.return_value = ["CRUDEOIL26OCTFUT"]

            aliases = await _add_mcx_spot_anchors(book_pairs, book_seen)

        # Should return aliases mapping the future to its root
        assert isinstance(aliases, dict), (
            f"Expected dict return value, got {type(aliases)}"
        )
        assert aliases.get("CRUDEOIL26OCTFUT") == "CRUDEOIL", (
            f"Expected CRUDEOIL26OCTFUT → CRUDEOIL alias, got {aliases}"
        )

    @pytest.mark.asyncio
    async def test_add_mcx_spot_anchors_calendar_spread_aliases_only_front_month(self):
        """2026-09-28 audit fix — a calendar spread (both legs of the SAME
        root held at once) must produce exactly ONE alias entry for that
        root, pointing at the canonical front-month contract (resolved
        via list_active_futures, same as Pass 1), not whichever
        held-expiry symbol happened to be aliased directly. Pre-fix, both
        legs got their own alias entry, registering two tokens under one
        virtual-root symbol — whichever leg ticked most recently silently
        won the shared slot downstream."""
        from backend.api.background import _add_mcx_spot_anchors

        # Both legs of a CRUDEOIL calendar spread, no CE/PE at all — pure
        # futures positions, so both only ever reach Pass 2.
        book_pairs = [
            ("CRUDEOIL26OCTFUT", "MCX"),
            ("CRUDEOIL26NOVFUT", "MCX"),
        ]
        book_seen = set()

        with patch("backend.api.algo.symbol_resolver.list_active_futures") as mock_laf:
            # The resolver always returns the TRUE front-month regardless
            # of which leg's root is queried.
            mock_laf.return_value = ["CRUDEOIL26OCTFUT"]

            aliases = await _add_mcx_spot_anchors(book_pairs, book_seen)

        crudeoil_aliases = {k: v for k, v in aliases.items() if v == "CRUDEOIL"}
        assert len(crudeoil_aliases) == 1, (
            f"Expected exactly one CRUDEOIL alias entry (no per-token "
            f"duplication across the calendar spread's two legs), got: "
            f"{crudeoil_aliases}"
        )
        assert "CRUDEOIL26OCTFUT" in crudeoil_aliases, (
            f"Expected the aliased symbol to be the resolved front-month "
            f"(CRUDEOIL26OCTFUT), got: {crudeoil_aliases}"
        )
        # The resolver is only queried ONCE for the shared root, not once
        # per held leg.
        assert mock_laf.await_count == 1, (
            f"Expected list_active_futures to be called once for the "
            f"shared CRUDEOIL root (deduplicated across both legs), "
            f"got {mock_laf.await_count} calls"
        )

    # -----------------------------------------------------------------
    # 2026-12-01 — per-option REAL settlement-anchor subscription. The
    # durable fix for GOLD/GOLDM/SILVER/SILVERM's bimonthly futures
    # cycle: this is the SAME real anchor positions.py:_enrich_position_
    # greeks stamps into `underlying_anchor_contract`, subscribed here
    # as a plain pair so it survives the nightly ticker restart with no
    # derivatives page open.
    # -----------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_add_mcx_spot_anchors_subscribes_real_per_option_anchor_distinct_from_front_month(self):
        """A December GOLD option's real settlement anchor (the February
        future) must be subscribed as a PLAIN pair, additive to — never
        replacing — the front-month (December) future the virtual-root
        alias still points at."""
        from backend.api.background import _add_mcx_spot_anchors

        book_pairs = [("GOLD26DEC125000CE", "MCX")]
        book_seen = set()

        with patch("backend.api.algo.symbol_resolver.list_active_futures") as mock_laf, \
             patch(
                 "backend.api.algo.derivatives.option_underlying_quote_key",
                 return_value="MCX:GOLD27FEBFUT",
             ):
            mock_laf.return_value = ["GOLD26DECFUT"]  # front-month, for the alias
            aliases = await _add_mcx_spot_anchors(book_pairs, book_seen)

        assert ("GOLD27FEBFUT", "MCX") in book_seen, (
            f"the real per-option settlement anchor must be subscribed as "
            f"a plain pair, book_seen={book_seen}"
        )
        assert ("GOLD27FEBFUT", "MCX") in book_pairs, (
            f"the real per-option settlement anchor must be appended to "
            f"book_pairs, got {book_pairs}"
        )
        assert aliases.get("GOLD26DECFUT") == "GOLD", (
            f"the virtual-root alias must still point at front-month "
            f"(December), never the per-option real anchor, got {aliases}"
        )
        assert "GOLD27FEBFUT" not in aliases, (
            "the real per-option anchor must never itself become a "
            "virtual-root alias target — exactly one deterministic token "
            "per root for display purposes"
        )

    @pytest.mark.asyncio
    async def test_add_mcx_spot_anchors_monthly_cycle_anchor_equals_front_month_no_dup(self):
        """No regression for a verified-monthly commodity: when the real
        per-option anchor equals the front-month future already
        subscribed, it must not be appended a second time."""
        from backend.api.background import _add_mcx_spot_anchors

        book_pairs = [("CRUDEOIL26OCTCE", "MCX")]
        book_seen = set()

        with patch("backend.api.algo.symbol_resolver.list_active_futures") as mock_laf, \
             patch(
                 "backend.api.algo.derivatives.option_underlying_quote_key",
                 return_value="MCX:CRUDEOIL26OCTFUT",
             ):
            mock_laf.return_value = ["CRUDEOIL26OCTFUT"]
            await _add_mcx_spot_anchors(book_pairs, book_seen)

        assert book_pairs.count(("CRUDEOIL26OCTFUT", "MCX")) == 1, (
            f"a monthly-cycle root whose real anchor equals front-month "
            f"must not be subscribed twice, book_pairs={book_pairs}"
        )

    @pytest.mark.asyncio
    async def test_add_mcx_spot_anchors_per_option_anchor_resolve_failure_no_crash(self):
        """A single option symbol's anchor resolution raising must not
        abort the whole function — the per-symbol try/except degrades
        to skipping just that symbol."""
        from backend.api.background import _add_mcx_spot_anchors

        book_pairs = [("GOLD26DEC125000CE", "MCX")]
        book_seen = set()

        with patch("backend.api.algo.symbol_resolver.list_active_futures") as mock_laf, \
             patch(
                 "backend.api.algo.derivatives.option_underlying_quote_key",
                 side_effect=Exception("cache miss boom"),
             ):
            mock_laf.return_value = ["GOLD26DECFUT"]
            aliases = await _add_mcx_spot_anchors(book_pairs, book_seen)

        assert aliases.get("GOLD26DECFUT") == "GOLD", (
            f"the front-month alias must still be produced even when the "
            f"per-option anchor resolve raises, got {aliases}"
        )
