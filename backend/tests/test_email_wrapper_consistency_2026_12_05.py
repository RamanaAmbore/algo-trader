"""test_email_wrapper_consistency_2026_12_05.py

2026-12-05 email-consistency fix — operator-reported bugs from real
screenshots: inconsistent background colour (some emails white, some
dark navy), content centered on some emails but the trailing tag-pill
row left-aligned (misalignment WITHIN the same email), inconsistent
table row colouring, inconsistent mobile column-width behaviour.

Root cause: FOUR independent HTML wrappers (three named in the original
diagnosis — `alert_utils._email_message()`, `alert_utils.
order_failure_messages()`, `event_agents._send_channel()`'s own bare
`<pre>` fallback — plus a fourth discovered during this fix,
`events.py:_build_dispatch_email_body()`). All four now build INNER
content only and route through the ONE shared `_build_email_body()` in
`alert_utils.py`, called exactly once, in `event_agents._send_channel`.

This file asserts the structural invariants directly (not via a full
dispatch round-trip, which the pre-existing golden tests in
test_alert_golden.py / test_alert_channel_collapse.py / test_events_
dispatch.py already pin byte-for-byte)."""

import re

import pytest

from backend.shared.helpers.alert_utils import (
    _build_email_body, _email_message, order_failure_messages,
    _email_alert_body, _EMAIL_BG, _EMAIL_PANEL_BG, _EMAIL_PANEL_ALT,
)
from backend.api.algo.events import _build_dispatch_email_body
from backend.api.algo.grammar_tokens.format_html_table import _html_table


# ── 1. One shared wrapper, one consistent background/alignment, for ───
#      every former wrapper type ───────────────────────────────────────

def _opening_shell(html: str) -> str:
    """The shared shell's own opening substring, up to and including
    the content div's opening tag — identical across every caller."""
    idx = html.index("<p") if "<p" in html else html.index("<table")
    return html[:idx]


class TestOneSharedWrapperForEveryFormerWrapperType:
    def test_email_message_inner_content_shares_the_wrapper(self):
        _subj, inner = _email_message(
            email_prefix_full="RamboQuant Agent: ", subject_detail="X",
            agent_line="", branch_tag="", mode_tag="", sim_mode=False,
            branch="main", tg_prefix_full="Agent", ist_display="10:00:00 IST",
            email_table_html="<p>x</p>",
        )
        wrapped = _build_email_body(inner)
        assert wrapped.startswith(
            f"<html><body style='font-family:sans-serif;background-color:{_EMAIL_BG};"
        )
        assert "margin:0 auto" not in wrapped
        assert wrapped.endswith("</div></body></html>")

    def test_order_failure_messages_inner_content_shares_the_wrapper(self):
        _tg, _subj, inner = order_failure_messages(
            masked="ZG####", symbol="X", exchange="NFO", side="SELL",
            qty=1, mode="live", source="chase", error="boom",
            suppressed_count=0, ist_disp="10:00:00 IST",
        )
        wrapped = _build_email_body(inner)
        assert wrapped.startswith(
            f"<html><body style='font-family:sans-serif;background-color:{_EMAIL_BG};"
        )
        assert "margin:0 auto" not in wrapped
        assert wrapped.endswith("</div></body></html>")

    def test_build_dispatch_email_body_inner_content_shares_the_wrapper(self):
        inner = _build_dispatch_email_body(
            agent_name="Agent X", agent_id=1, sim_tag="", branch="main",
            branch_tag="", ist_display="10:00:00 IST", condition_text="pnl > 1000",
            sim_mode=False,
        )
        wrapped = _build_email_body(inner)
        assert wrapped.startswith(
            f"<html><body style='font-family:sans-serif;background-color:{_EMAIL_BG};"
        )
        assert "margin:0 auto" not in wrapped
        assert wrapped.endswith("</div></body></html>")

    def test_bare_pre_fallback_shares_the_wrapper(self):
        import html as _html
        inner = (
            f"<pre style='white-space:pre-wrap;font-family:monospace'>"
            f"{_html.escape('plain renderer body text')}</pre>"
        )
        wrapped = _build_email_body(inner)
        assert wrapped.startswith(
            f"<html><body style='font-family:sans-serif;background-color:{_EMAIL_BG};"
        )
        assert "margin:0 auto" not in wrapped
        assert wrapped.endswith("</div></body></html>")
        assert "plain renderer body text" in wrapped

    def test_all_four_former_wrapper_types_share_byte_identical_opening_shell(self):
        """The real regression: before this fix, three of these four
        built their OWN `<html><body ...>` prefix, each with a
        different background colour (or none at all). Now every one of
        them, once wrapped through `_build_email_body()`, shares the
        EXACT same opening shell string."""
        _s1, inner1 = _email_message(
            email_prefix_full="RamboQuant Agent: ", subject_detail="X",
            agent_line="", branch_tag="", mode_tag="", sim_mode=False,
            branch="main", tg_prefix_full="Agent", ist_display="10:00:00 IST",
            email_table_html="<p>x</p>",
        )
        _s2, _subj2, inner2 = order_failure_messages(
            masked="ZG####", symbol="X", exchange="NFO", side="SELL",
            qty=1, mode="live", source="chase", error="boom",
            suppressed_count=0, ist_disp="10:00:00 IST",
        )
        inner3 = _build_dispatch_email_body(
            agent_name="Agent X", agent_id=1, sim_tag="", branch="main",
            branch_tag="", ist_display="10:00:00 IST", condition_text="pnl > 1000",
            sim_mode=False,
        )
        inner4 = "<pre style='white-space:pre-wrap;font-family:monospace'>plain body</pre>"

        shells = [_opening_shell(_build_email_body(i)) for i in (inner1, inner2, inner3, inner4)]
        assert len(set(shells)) == 1, f"opening shells diverge: {shells}"
        # And none of the four regresses to the centering bug.
        for i in (inner1, inner2, inner3, inner4):
            assert "margin:0 auto" not in _build_email_body(i)


# ── 2. The tag-pill lands INSIDE the content div, structurally ─────────

class TestTagPillLandsInsideTheContentDiv:
    def test_pill_sits_before_the_divs_own_closing_tag(self):
        wrapped = _build_email_body("<p>x</p>", tag_pill_html="<div class='pill'>P</div>")
        # Exact, deterministic shape — `_build_email_body` is a pure
        # string template, so this is not a fuzzy substring check.
        assert wrapped == (
            f"<html><body style='font-family:sans-serif;background-color:{_EMAIL_BG};"
            f"color:#c8d8f0;margin:0;padding:18px'>"
            f"<div style='max-width:760px;margin:0'>"
            f"<p>x</p>"
            f"<div class='pill'>P</div>"
            f"</div></body></html>"
        )
        # Structural assertion: the pill is the LAST thing inside the
        # content div, before that div's own closing tag — never
        # spliced in after the div has already closed.
        assert wrapped.index("<div class='pill'>") < wrapped.rindex("</div></body></html>")

    def test_no_pill_is_a_complete_no_op(self):
        assert _build_email_body("<p>x</p>") == _build_email_body("<p>x</p>", tag_pill_html="")

    @pytest.mark.asyncio
    async def test_send_channel_renders_the_pill_inside_the_div_not_after_it(self):
        """Integration: drive one real `_send_channel()` email call with
        `rec` set, so the real `_agent_pill_html()` pill is computed and
        passed through — confirms the full path (not just the pure
        `_build_email_body()` unit above) places it correctly."""
        from types import SimpleNamespace
        from unittest.mock import patch
        from backend.api.algo import event_agents as ea
        import backend.shared.helpers.utils as u

        sent = {}

        def _fake_send(title, body, tg=None, email=None, recipients=None, **k):
            sent["email"] = email
            return True

        agent = SimpleNamespace(slug="order-failure-alert", tier="urgent")
        rec = {"extra": {"agent_id": None, "agent_name": None, "level": "WARNING"}}
        out = ("Order Rejected: X", "body", "body", ("Subj", "<p>content</p>"))
        with patch.object(u, "is_enabled", lambda cap: True), \
             patch.dict(ea.CHANNELS, {"email": ("mail", _fake_send)}):
            ok = await ea._send_channel({"channel": "email", "enabled": True}, out, agent, rec)
        assert ok
        subject, html_body = sent["email"]
        assert subject == "Subj"
        # The pill (built from `agent`/`rec`) is INSIDE the content div
        # — i.e. it appears before the div's own closing tag, never
        # after it the way the old `</body>`-splice allowed.
        content_div_close = html_body.rindex("</div></body></html>")
        pill_marker = "margin-top:10px"  # `_agent_pill_html()`'s own wrapper div style
        assert pill_marker in html_body
        assert html_body.index(pill_marker) < content_div_close
        assert "<p>content</p>" in html_body
        assert html_body.index("<p>content</p>") < html_body.index(pill_marker)


# ── 3. The agent-condition table and the order-failure table share ─────
#      the SAME alternating-stripe colours ─────────────────────────────

class TestSharedAlternatingStripeAcrossTables:
    def test_email_alert_body_and_order_failure_table_share_stripe_colors(self):
        rows_a = [
            {'section': 'Positions', 'scope': 'ACC1', 'kind': 'static_abs',
             'pnl': -1000.0, 'pct': None, 'rate_val': None, 'threshold': '-₹500'},
            {'section': 'Positions', 'scope': 'ACC2', 'kind': 'rate_abs',
             'pnl': -2000.0, 'pct': None, 'rate_val': -100.0, 'threshold': '-₹6,000/min'},
        ]
        html_alert = _email_alert_body(rows_a)
        html_order_fail = _html_table(("Field", "Value"), [("A", "1"), ("B", "2")])
        assert _EMAIL_PANEL_BG in html_alert and _EMAIL_PANEL_BG in html_order_fail
        assert _EMAIL_PANEL_ALT in html_alert and _EMAIL_PANEL_ALT in html_order_fail

    def test_no_per_kind_row_tint_remains(self):
        """2026-11 per-rule-kind tints (amber for static, red for rate,
        slate for fund-negative) are removed — only the plain
        alternating stripe remains."""
        rows = [
            {'section': 'Positions', 'scope': 'ACC1', 'kind': 'static_pct',
             'pnl': -1000.0, 'pct': -1.0, 'rate_val': None, 'threshold': '-1.0%'},
            {'section': 'Positions', 'scope': 'ACC2', 'kind': 'rate_abs',
             'pnl': -2000.0, 'pct': None, 'rate_val': -100.0, 'threshold': '-₹6,000/min'},
            {'section': 'Funds', 'scope': 'ACC3', 'kind': 'negative_margin',
             'pnl': -500.0, 'pct': None, 'rate_val': None, 'threshold': '-₹0'},
        ]
        html = _email_alert_body(rows)
        for retired_tint in ("#3a2c10", "#3a1010", "#1f2a3f"):
            assert retired_tint not in html, f"retired per-kind tint {retired_tint} leaked into the table"


# ── 4. A long cell value wraps instead of overflowing, in BOTH tables ──

class TestLongCellValueWrapsInBothTables:
    def test_html_table_long_value_wraps(self):
        long_value = "A" * 150
        html = _html_table(("Account", "Detail"), [("Z1234", long_value)])
        td_styles = re.findall(r"<td style='([^']*)'>", html)
        assert td_styles
        for style in td_styles:
            assert "nowrap" not in style
            assert "word-break" in style and "overflow-wrap" in style

    def test_email_alert_body_long_scope_value_wraps(self):
        long_scope = "VERY_LONG_ACCOUNT_SCOPE_NAME_" + "X" * 120
        rows = [{
            'section': 'Positions', 'scope': long_scope, 'kind': 'static_abs',
            'pnl': -1000.0, 'pct': None, 'rate_val': None, 'threshold': '-₹500',
        }]
        html = _email_alert_body(rows)
        td_styles = re.findall(r"<td style='([^']*)'>", html)
        assert td_styles
        for style in td_styles:
            assert "nowrap" not in style
            assert "word-break" in style and "overflow-wrap" in style
        assert long_scope in html


# ── 5. `_html_table()`'s raw-string sub-row passthrough extension ──────

class TestHtmlTableRawSubrowPassthrough:
    def test_raw_subrow_inserted_verbatim_and_does_not_shift_alternation(self):
        subrow = "<tr><td colspan='2' style='background-color:#0d1829'>DETAIL</td></tr>"
        rows = [("A", "1"), subrow, ("B", "2"), ("C", "3")]
        html = _html_table(("X", "Y"), rows)
        assert "DETAIL" in html
        # Row "A" (index 0, even) and row "B" (the next REAL row after
        # the raw subrow) must get the SAME alternation they would have
        # without the subrow in between — i.e. "A" gets the base style,
        # "B" gets the alt style (odd), "C" gets the base style again.
        td_styles = re.findall(r"<td style='([^']*)'>([^<]*)</td>", html)
        values_to_style = {v: s for s, v in td_styles if v in ("1", "2", "3")}
        assert _EMAIL_PANEL_BG in values_to_style["1"]
        assert _EMAIL_PANEL_ALT in values_to_style["2"]
        assert _EMAIL_PANEL_BG in values_to_style["3"]
