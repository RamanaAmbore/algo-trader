"""Tests for `unmask_account()` and the two generic account-field remap
helpers (`remap_account_keyed_dict`, `remap_account_field_rows`) in
`backend/shared/helpers/utils.py`.

2026-11-29 — added for the "masking for other grids and historical
grid is not consistent" fix: `BrokerPnlHistory.account` is always
already-masked at write time, so `/pnl-by-account-month` had no way to
show an admin/designated caller the SAME real codes they see on
Positions/Holdings. `unmask_account()` is the reverse of the existing
`mask_account()`, resolved via the live `_REGISTRY` the real app
builds in `register_accounts()`. The two remap helpers are the shared,
reusable "apply a translation to every account-carrying field in a
result shape" primitives — composed by
`history.py:_unmask_pnl_by_account_month_result()`, and intended for
any sibling endpoint with the same masked-at-source shape, not a
one-off for this single route.

Tests patch `backend.shared.helpers.utils._REGISTRY` directly rather
than calling the real `register_accounts()` — this file is about the
reverse-lookup and remap mechanics, not the registry-build algorithm
itself (covered separately, e.g. `test_dhan_client_id_mask_alias.py`).
"""
from __future__ import annotations

from unittest.mock import patch

from backend.shared.helpers.utils import (
    mask_account,
    remap_account_field_rows,
    remap_account_keyed_dict,
    unmask_account,
)

_REGISTRY = {
    "ZG0790": "Z1####",
    "ZJ6294": "Z2####",
    "DH3747": "D1####",
    "DH6847": "D2####",
}


class TestUnmaskAccount:
    def test_resolves_a_registered_masked_form_to_the_real_code(self):
        with patch("backend.shared.helpers.utils._REGISTRY", _REGISTRY):
            assert unmask_account("Z1####") == "ZG0790"
            assert unmask_account("D2####") == "DH6847"

    def test_is_the_true_inverse_of_mask_account_for_every_registered_account(self):
        with patch("backend.shared.helpers.utils._REGISTRY", _REGISTRY):
            for real in _REGISTRY:
                assert unmask_account(mask_account(real)) == real

    def test_total_passes_through_unchanged(self):
        with patch("backend.shared.helpers.utils._REGISTRY", _REGISTRY):
            assert unmask_account("TOTAL") == "TOTAL"

    def test_empty_string_passes_through_unchanged(self):
        with patch("backend.shared.helpers.utils._REGISTRY", _REGISTRY):
            assert unmask_account("") == ""

    def test_an_unregistered_value_is_left_unresolved_not_guessed(self):
        """A masked form for an account that has been removed from the
        live registry (or a value that was never masked at all)
        degrades to "unchanged" — never a wrong real account, never a
        crash."""
        with patch("backend.shared.helpers.utils._REGISTRY", {}):
            assert unmask_account("Z1####") == "Z1####"
        with patch("backend.shared.helpers.utils._REGISTRY", _REGISTRY):
            assert unmask_account("Q9####") == "Q9####"

    def test_never_raises_on_a_real_raw_code_that_was_never_masked(self):
        """If something upstream ever hands this a real code by
        mistake (not actually masked), it is not a registered MASKED
        value, so it passes through unchanged rather than crashing or
        silently resolving to something else."""
        with patch("backend.shared.helpers.utils._REGISTRY", _REGISTRY):
            assert unmask_account("ZG0790") == "ZG0790"


class TestRemapAccountKeyedDict:
    def test_remaps_bare_string_keys(self):
        d = {"Z1####": 100.0, "Z2####": 200.0}
        with patch("backend.shared.helpers.utils._REGISTRY", _REGISTRY):
            out = remap_account_keyed_dict(d, unmask_account)
        assert out == {"ZG0790": 100.0, "ZJ6294": 200.0}

    def test_remaps_only_the_first_element_of_a_tuple_key(self):
        """Mirrors get_pnl_by_account_month()'s `cells` shape:
        `(account, month) -> pnl`. The month half of the key must
        survive untouched."""
        d = {("Z1####", "2026-10"): 50000.0, ("Z2####", "2026-11"): 9000.0}
        with patch("backend.shared.helpers.utils._REGISTRY", _REGISTRY):
            out = remap_account_keyed_dict(d, unmask_account)
        assert out == {("ZG0790", "2026-10"): 50000.0, ("ZJ6294", "2026-11"): 9000.0}

    def test_values_are_never_touched_only_keys(self):
        d = {"Z1####": {"nested": "value", "untouched": True}}
        with patch("backend.shared.helpers.utils._REGISTRY", _REGISTRY):
            out = remap_account_keyed_dict(d, unmask_account)
        assert out == {"ZG0790": {"nested": "value", "untouched": True}}

    def test_works_identically_with_mask_account_as_the_translate_fn(self):
        """Same helper, opposite direction — proves it's genuinely
        translate-agnostic, not hand-tuned to unmask_account."""
        d = {"ZG0790": 1.0, "ZJ6294": 2.0}
        with patch("backend.shared.helpers.utils._REGISTRY", _REGISTRY):
            out = remap_account_keyed_dict(d, mask_account)
        assert out == {"Z1####": 1.0, "Z2####": 2.0}

    def test_empty_dict_returns_empty_dict(self):
        assert remap_account_keyed_dict({}, unmask_account) == {}


class TestRemapAccountFieldRows:
    def test_remaps_the_default_account_field_in_place(self):
        rows = [
            {"account": "Z1####", "month": "2026-10", "realized_pnl": 30000.0},
            {"account": "Z2####", "month": "2026-11", "realized_pnl": 9000.0},
        ]
        with patch("backend.shared.helpers.utils._REGISTRY", _REGISTRY):
            out = remap_account_field_rows(rows, unmask_account)
        assert out is rows  # same list object, mutated in place
        assert rows[0]["account"] == "ZG0790"
        assert rows[1]["account"] == "ZJ6294"
        # Non-account fields are untouched.
        assert rows[0]["month"] == "2026-10"
        assert rows[0]["realized_pnl"] == 30000.0

    def test_honours_a_custom_field_name(self):
        rows = [{"owner": "Z1####"}]
        with patch("backend.shared.helpers.utils._REGISTRY", _REGISTRY):
            remap_account_field_rows(rows, unmask_account, field="owner")
        assert rows[0]["owner"] == "ZG0790"

    def test_empty_rows_list_is_a_no_op(self):
        assert remap_account_field_rows([], unmask_account) == []
