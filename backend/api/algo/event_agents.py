"""Event agents: each new log record is matched at once and sent without cooldown, latch, or cycle.

An event agent is an agents row with kind='event'. Its conditions are a log leaf, its
events list names the channels, and its actions carry a render key that picks the message
format. Only the API process dispatches, so each record is sent once.
"""
import asyncio
import html
import sys
import time
from datetime import timezone
from types import SimpleNamespace

from sqlalchemy import select

from backend.api.algo import alert_routing, fill_notify
from backend.api.algo.agent_evaluator import Context, evaluate
from backend.shared.helpers.error_alerts import RepeatGate, clean_message
from backend.shared.helpers.ramboq_logger import get_logger

# Logger name deliberately pinned to "backend.api.algo.events" (NOT this
# module's own __name__) — the "log" channel's send function below is a
# direct port of events.py's old _log_channel, and every LogEvent row it
# writes must keep showing up under that same logger name so stored rows
# look identical to what they did before the Sprint 6 move.
_EVENTS_LOGGER = get_logger("backend.api.algo.events")

# This module's OWN logger (`backend.api.algo.event_agents`) — used ONLY
# for the per-record dispatch trace (council item 4), a pure DEBUG
# diagnostic that must never itself reach a real channel. This exact
# module name is one of `log_store.py`'s own `_SKIP_PREFIXES`, so
# anything logged via `_logger` is structurally guaranteed to never be
# captured by `LogStoreHandler` — correct for a diagnostic, but it is
# NOT used for the catch-all self-alert (council item 5) below: that
# alert's whole point is to reach a real operator-visible channel
# (Telegram/ntfy/email), which a skip-listed logger can never do (2026-10
# fix — the first version of this code logged the self-alert via
# `_logger` too, which meant it could never fire a real notification,
# only ever reach stderr — exactly the "silent" failure mode item 5 was
# written to prevent). See `_emit_unrouted_self_alert()`'s docstring for
# where that alert is actually logged, and `_UNROUTED_ALERT_EVENT` for
# this module's real recursion guard.
_logger = get_logger(__name__)

_CACHE_S = 60.0
_cache: dict = {"at": float("-inf"), "agents": []}


def _render_fill(rec: dict) -> tuple[str, str, str]:
    """Order fill notification — side, qty, symbol, fill price."""
    extra = rec.get("extra") or {}
    row = SimpleNamespace(
        id=extra.get("order_id"), account=extra.get("account"), symbol=extra.get("symbol"),
        exchange=extra.get("exchange"), transaction_type=extra.get("transaction_type"),
        quantity=extra.get("quantity"), fill_price=extra.get("fill_price"), product=extra.get("product"),
        engine=extra.get("engine"), agent_name=extra.get("agent_name"),
        # 2026-11-08 audit fix (item 8) — `agent_id` now rides along too
        # (see `fill_notify.notify_fills()`'s own comment). Without it,
        # a real agent whose name failed to resolve rendered as the
        # false "manual" instead of the honest "Agent #{id}".
        agent_id=extra.get("agent_id"),
    )
    when = rec.get("ts")
    if when is not None and when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    title, body = fill_notify.format_fill_message(row, when=when)
    # 2026-11-05 live fix (operator: "agent label is not showing at the
    # top... tags at the bottom are not starting in a new line") —
    # `body` already leads with `format_notification_header()`'s origin
    # line (see format_fill_message's own docstring), but a bare
    # (title, body) 2-tuple left `tg` (out[2]) unset. `_send_telegram_
    # html`'s fallback is `tg or f"{title}\n{body}"`, which prepended
    # the redundant "Order filled: ..." title ahead of body, pushing the
    # real "Agent: ..." line down to line 2 — not at the top despite
    # `format_fill_message` building it that way. Matches the
    # established convention every other correctly-behaving renderer in
    # this file uses (`_render_order_cancelled`/`_render_agent_close_
    # hold`/etc.): `tg=body` explicitly, so Telegram sends `body` alone.
    return title, body, body


RENDERS: dict = {}
_unknown_renders: set[str] = set()
_gate = None


def _get_gate():
    global _gate
    if _gate is None:
        from backend.shared.helpers.alert_utils import _get_redis
        from backend.shared.helpers.error_alerts import SharedRepeatGate
        client = _get_redis()
        _gate = SharedRepeatGate(client) if client is not None else RepeatGate()
    return _gate


def _render_chase_cancel(rec: dict) -> tuple[str, str, str]:
    """Chase cancel-and-replace could not confirm the cancel landed.

    Returns `tg=body` explicitly (2026-11-05 fix, same bug class as
    `_render_fill` — see that function's own comment) — `body` already
    leads with `format_notification_header()`'s origin line; a bare
    2-tuple left `_send_telegram_html` to fall back to
    `f"{title}\n{body}"`, pushing the origin line down to line 2."""
    from backend.shared.helpers.utils import mask_account_in_text
    from backend.shared.helpers.date_time_utils import timestamp_display
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    # 2026-10 audit fix: the prior wording
    # "after attempt {attempt}/{quantity-remaining_qty} filled." reads
    # like a fraction (attempt N of M attempts), but the denominator is
    # actually "contracts already filled so far" — an unrelated number.
    # Spelled out unambiguously below.
    filled_so_far = x.get('quantity', 0) - x.get('remaining_qty', 0)
    # 2026-11-06 (operator: "process -> alert agent, agent/manual ->
    # process -> alert agent... this additional info should be also
    # displayed") — "Source: chase triggered manually"/"Source: chase
    # triggered by {agent}" replaces the plain "Agent: {origin}" label.
    # `agent_id` threading is UNCHANGED (still the chase loop's own
    # AlgoOrder context) — it now feeds the trigger half of the new
    # sentence via `resolve_source()`'s branch 1, not the primary label.
    # `source_type`/`source_name` are read from the PRODUCER's own extra
    # dict (chase.py sets them alongside `agent_id`) rather than
    # hardcoded here, so `_agent_tag_line()`'s own `#<process>` tag
    # (built from this SAME `extra` dict) can never disagree with the
    # header text — falls back to the literal default only if a
    # producer somehow omits it.
    origin_header = format_notification_header(
        None, x.get('agent_id'), ist_display=timestamp_display(),
        source_type=x.get('source_type') or "process",
        source_name=x.get('source_name') or "chase",
        trigger_known=_order_scope_trigger_known(x),
    )
    body = (
        f"{origin_header}\n"
        f"{x.get('transaction_type')} {x.get('symbol')} — cancel of order {x.get('order_id')} "
        f"on {x.get('account')} could not be confirmed after attempt "
        f"{x.get('attempt')} ({filled_so_far} contracts filled so far). "
        f"Chase ABORTED, no replacement placed — verify the broker's order "
        f"book; the old order may still be live."
    )
    masked_body = mask_account_in_text(body)
    return "Chase cancel unconfirmed — possible resting duplicate order", masked_body, masked_body


def _render_partial_gtt(rec: dict) -> tuple[str, str, str]:
    """Only some of a parent order's planned GTTs were placed.

    Returns `tg=body` explicitly (2026-11-05 fix — see `_render_fill`'s
    own comment for the bug class)."""
    from backend.shared.helpers.date_time_utils import timestamp_display
    from backend.shared.helpers.alert_utils import format_notification_header
    from backend.shared.helpers.utils import mask_account_in_text
    x = rec.get("extra") or {}
    # 2026-11-06 — "Source: template attach triggered manually/by
    # {agent}" replaces the plain "Agent: {origin}" label. `agent_id`
    # threading is unchanged. `source_type`/`source_name` are read from
    # the producer's own extra dict (`orders_place.py` sets them
    # alongside `agent_id`), so the trailing `#<process>` tag (built
    # from this SAME dict) can never disagree with the header.
    origin_header = format_notification_header(
        None, x.get('agent_id'), ist_display=timestamp_display(),
        source_type=x.get('source_type') or "process",
        source_name=x.get('source_name') or "template attach",
        trigger_known=_order_scope_trigger_known(x),
    )
    # 2026-10 notification-masking audit: `errors` can carry a raw account
    # code (e.g. a broker-resolution KeyError text) — scrub as
    # defense-in-depth, matching `order_failure_messages()`'s pattern.
    errors_text = mask_account_in_text('; '.join(x.get('errors') or [])) or ""
    body = (
        f"{origin_header}\n"
        f"parent #{x.get('parent_row_id')} {x.get('parent_symbol')}: "
        f"{x.get('placed')}/{x.get('planned')} GTTs placed. "
        f"Errors: {errors_text}"
    )
    return "Partial GTT placement", body, body


def _render_template_attach(rec: dict) -> tuple[str, str, str]:
    """Template exit attach outcome — unprotected position, wing skip/reject.

    2026-10 audit fix: leads with `format_notification_header()` (origin
    + dual-tz timestamp) — this renderer previously had NO origin line at
    all, and appended a bare trailing timestamp instead; both are now
    fixed, matching every other order-scoped renderer in this file.
    `agent_id` is read from `x.get('agent_id')`, now populated for all
    four branches (see the `template_attach.py` call sites: wing_hard_reject
    threads `parent_agent_id` through the wing-scan helper chain;
    wing_unprotected reads `result.plan.parent_agent_id`).

    Returns `tg=body` explicitly (2026-11-05 fix — see `_render_fill`'s
    own comment for the bug class) — computed once below rather than
    duplicated at each of the 5 branches' own return."""
    from backend.shared.helpers.date_time_utils import timestamp_display
    from backend.shared.helpers.utils import mask_account_in_text
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    ev = x.get("alert_event")
    ts = timestamp_display()
    # 2026-11-06 — "Source: GTT wing triggered manually/by {agent}"
    # replaces the plain "Agent: {origin}" label. `agent_id` threading
    # is unchanged. `source_type`/`source_name` are read from the
    # producer's own extra dict (`template_attach.py` sets them
    # alongside `agent_id` on all 4 wing_* branches), so the trailing
    # `#<process>` tag can never disagree with the header.
    header = format_notification_header(
        None, x.get('agent_id'), ist_display=ts,
        source_type=x.get('source_type') or "process",
        source_name=x.get('source_name') or "GTT wing",
        trigger_known=_order_scope_trigger_known(x),
    )
    # 2026-10 notification-masking audit: `reason` is free-caller text that
    # can embed a raw broker account code — scrub as defense-in-depth,
    # matching `order_failure_messages()`'s existing pattern.
    reason = mask_account_in_text(str(x.get('reason'))) if x.get('reason') is not None else x.get('reason')
    if ev == "wing_unprotected":
        title, body = ("Unprotected SELL position",
                f"{header}\n"
                f"GTTs placed (ids: {x['gtt_ids_text']}) but wing failed: {reason} | "
                f"order #{x['parent_order_id']} {x['symbol']} {x['exchange']}")
    elif ev == "wing_hard_reject":
        title, body = ("Wing scan hard-rejected",
                f"{header}\n{reason} | {x['symbol']} {x['exchange']} target ₹{x['target_premium']:.2f}")
    elif ev == "wing_skip":
        title, body = ("Wing attach skipped",
                f"{header}\n{reason} | order #{x['parent_order_id']} {x['symbol']} {x['exchange']}")
    elif ev == "wing_offset_skip":
        title, body = ("Wing offset attach skipped",
                f"{header}\n{reason} | order #{x['parent_order_id']} {x['symbol']} {x['exchange']}")
    else:
        # Fallback dumps the whole `extra` dict raw — may embed an `account`
        # key or an account-shaped code inside a nested value; scrub the
        # stringified dump too.
        title, body = "Template attach", f"{header}\n{mask_account_in_text(f'{x}')}"
    return title, body, body


def _render_order_failure(rec: dict) -> tuple:
    """A live order was rejected or failed to place.

    2026-10 plain-text reversal: `order_failure_messages()` now builds a
    tag-free `tg_body`, so it is used directly for BOTH the ntfy and
    telegram slots — `_html_to_plain` is no longer called here. Running
    it on already-plain text would wrongly strip any literal `<...>` the
    raw broker error text happens to contain (e.g. "Insufficient funds
    <x>" from a broker's own rejection message)."""
    from backend.shared.helpers.alert_utils import order_failure_messages
    x = rec.get("extra") or {}
    tg_body, subject, email_body = order_failure_messages(
        masked=x["masked"], symbol=x["symbol"], exchange=x["exchange"], side=x["side"],
        qty=x["qty"], mode=x["mode"], source=x["source"], error=x["error"],
        suppressed_count=x["suppressed_count"], ist_disp=x["ist_disp"],
        agent_id=x.get("agent_id"), agent_name=x.get("agent_name"),
    )
    return f"Order Rejected: {x['symbol']} {x['side']}", tg_body, tg_body, (subject, email_body)


def _template_guard_message(*, template_slug, applies_to, reason, parent_order_id, parent_side,
                            parent_qty, parent_symbol, parent_fill_price, parent_account,
                            ist_label, agent_id: "int | None" = None) -> str:
    """Plain-text body of the template guard alert.

    Moved verbatim from `backend.api.algo.template_attach.template_guard_message`
    (Bracket/Template-GTT removal, T3.1, 2026-11) so this renderer stays
    structurally complete after that module's deletion — nothing produces
    a `template_guard` alert_event anymore (its one producer,
    `template_attach._fire_guard_alert`, was deleted with it), so this
    renderer is unreachable in practice, but is kept intact rather than
    stripped to avoid a cascade into `SEEDED_AGENTS`/`ALERT_EVENT_DISPATCH`/
    `SEED_VERSION`/the golden SHA tests/the frontend fixture test."""
    from backend.shared.helpers.utils import mask_account
    from backend.shared.helpers.alert_utils import format_notification_header
    masked_account = mask_account(parent_account) if parent_account else parent_account
    origin_header = format_notification_header(None, agent_id, ist_display=ist_label).splitlines()[0]
    return (
        f"{origin_header}\n"
        f"⚠ Template guard fired — {ist_label}\n\n"
        f"order #{parent_order_id}\n"
        f"{parent_side} {parent_qty} {parent_symbol}\n"
        f"@ ₹{parent_fill_price:.2f}  ({masked_account})\n\n"
        f"template:    {template_slug}\n"
        f"applies_to:  {applies_to}\n"
        f"reason:      {reason}\n\n"
        f"Parent order FILLED. Exits NOT attached.\n"
        f"Arm exits manually if needed.\n\n"
        f"Fix: at /admin/templates, change this template's "
        f"'applies_to' to 'both' or 'buy_option'."
    )


def _render_template_guard(rec: dict) -> tuple:
    """A template exit guard fired (held/released/blocked an exit).

    4th element (email subject, body) added 2026-10 audit fix —
    TEMPLATE_GUARD_AGENT now carries an `email` channel per
    `template_attach.py:_fire_guard_alert`'s own docstring promise
    ("Email lands in the alert inbox — durable record for end-of-day
    review"), which previously had no renderer support for it at all.

    2026-10 plain-text reversal: `template_guard_message()` now returns
    plain text (no `<b>`/`<code>`), used directly for ntfy/telegram with
    no `_html_to_plain` pass. The email body can no longer reuse `tg`
    verbatim as-is — a bare `\\n` doesn't break a line in HTML, and a
    raw `<` in `reason` (e.g. "qty < lot_size") would corrupt the
    markup — so it wraps the ESCAPED plain text in `<pre>`, preserving
    both the line breaks and content.

    2026-12-05 email-consistency fix — returns INNER content only (no
    `<html><body>` of its own); wrapping happens once, in
    `_send_channel`, via `alert_utils._build_email_body()`.
    """
    x = rec.get("extra") or {}
    keys = ("template_slug", "applies_to", "reason", "parent_order_id", "parent_side", "parent_qty",
            "parent_symbol", "parent_fill_price", "parent_account", "ist_label", "agent_id")
    tg = _template_guard_message(**{k: x.get(k) for k in keys})
    title = "Template guard fired"
    email_subject = f"RamboQuant {title}: {x.get('parent_symbol') or ''}"
    email_body = f"<pre style='white-space:pre-wrap;font-family:monospace'>{html.escape(tg)}</pre>"
    return title, tg, tg, (email_subject, email_body)


def _template_attach_fail_message(*, order_id, symbol, account, err_summary, ist_label,
                                   agent_id: "int | None" = None,
                                   placed_untracked_ids: "list | None" = None) -> str:
    """Plain-text body of the template attach failure alert.

    Moved verbatim from
    `backend.api.algo.template_attach.template_attach_fail_message`
    (Bracket/Template-GTT removal, T3.1, 2026-11) — see
    `_template_guard_message`'s docstring above for why this renderer
    is kept intact (now structurally unreachable, since nothing
    produces a `template_attach_fail` alert_event anymore) rather than
    deleted."""
    from backend.shared.helpers.utils import mask_account, mask_account_in_text
    from backend.shared.helpers.alert_utils import format_notification_header
    err_summary_plain = mask_account_in_text(err_summary) or err_summary
    masked_account = mask_account(account) if account else account
    origin_header = format_notification_header(None, agent_id, ist_display=ist_label).splitlines()[0]
    if placed_untracked_ids:
        ids_plain = ", ".join(str(i) for i in placed_untracked_ids)
        footer = (
            f"Exits PLACED at broker (ids {ids_plain}) but NOT recorded — "
            f"OCO/trailing/cancel-on-close won't track them.\n"
            f"Do NOT arm manually; reconcile the broker GTT book."
        )
    else:
        footer = (
            f"Parent order FILLED. Exits NOT attached.\n"
            f"Arm exits manually if needed."
        )
    return (
        f"{origin_header}\n"
        f"⚠ Template attach failed — {ist_label}\n\n"
        f"order #{order_id}\n"
        f"symbol:   {symbol}\n"
        f"account:  {masked_account}\n\n"
        f"errors:   {err_summary_plain}\n\n"
        f"{footer}"
    )


def _render_attach_fail(rec: dict) -> tuple:
    """A template's exit GTTs/wing failed to attach to the filled parent.

    4th element (email subject, body) added 2026-10 audit fix — see
    `_render_template_guard`'s docstring for the rationale (same
    "durable record" promise, same prior gap).

    2026-10 plain-text reversal — same shape as `_render_template_guard`:
    `_template_attach_fail_message()` returns plain text, used directly
    for ntfy/telegram, and the email body wraps the escaped plain text
    in `<pre>` instead of reusing the old `<code>`-tagged HTML string.

    2026-12-05 email-consistency fix — returns INNER content only (no
    `<html><body>` of its own); wrapping happens once, in
    `_send_channel`, via `alert_utils._build_email_body()`."""
    x = rec.get("extra") or {}
    tg = _template_attach_fail_message(order_id=x.get("order_id"), symbol=x.get("symbol"),
                                       account=x.get("account"), err_summary=x.get("err_summary") or "",
                                       ist_label=x.get("ist_label"), agent_id=x.get("agent_id"),
                                       placed_untracked_ids=x.get("placed_untracked_ids"))
    title = "Template attach failed"
    email_subject = f"RamboQuant {title}: {x.get('symbol') or ''}"
    email_body = f"<pre style='white-space:pre-wrap;font-family:monospace'>{html.escape(tg)}</pre>"
    return title, tg, tg, (email_subject, email_body)


def _render_order_correction(rec: dict) -> tuple[str, str, str]:
    """Returns `tg=body` explicitly (2026-11-05 fix — see `_render_fill`'s
    own comment for the bug class).

    2026-10-23 order-poll consolidation — a background corrector
    (the open-order watchdog, the periodic order-poll sweep, or
    postback's non-blocking follow-up verification) found and fixed a
    stuck AlgoOrder row. This firing is itself the signal that some
    live path already failed to do its job on its own — see
    `backend/api/algo/order_poll.py`'s module docstring for exactly
    which callers fire it (deliberately NOT `list_active_chases` or
    the operator-triggered admin reconcile routes).

    Leads with `format_notification_header()` (2026-10-23 "every alert
    leads with its origin" invariant — same convention every other
    order-scoped renderer in this file uses, e.g. `_render_order_failure`
    via `order_failure_messages`) so this renderer doesn't silently skip
    the origin line every other renderer carries. `agent_id` comes from
    the corrected AlgoOrder row itself (`order_poll.py:_opo_postprocess`'s
    `static_agent_id`) — `None` resolves to "manual" via `resolve_origin`,
    same as any other agent-less order."""
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    # 2026-11-06 — "Source: {corrector} triggered manually/by {agent}"
    # replaces the plain "Agent: {origin}" label. The process name is
    # the real background corrector that fixed this row, read from the
    # producer's own `source_name` key (`order_poll.py` derives it from
    # its own `source` field — e.g. "order-poll", "postback-followup",
    # "open-order-watchdog", "chase-backstop" — as plain words, not one
    # of 3 fixed process names, since this renderer's real actor
    # genuinely varies per firing, unlike chase/template-attach's own
    # single subsystem) so the trailing `#<process>` tag (built from the
    # SAME extra dict) can never disagree with the header. `agent_id`
    # threading is unchanged.
    header = format_notification_header(
        None, x.get("agent_id"),
        source_type=x.get("source_type") or "process",
        source_name=x.get("source_name") or (x.get("source") or "order-poll").replace("-", " "),
        trigger_known=_order_scope_trigger_known(x),
    )
    title = f"Order corrected: {x.get('symbol') or ''} #{x.get('algo_order_id')}"
    # 2026-11-08 audit fix (item 8) — the trailing "(source=...)" suffix
    # was dropped: the header's own "Source: {process} ..." line above
    # already names the same corrector, so this was a redundant repeat
    # of the exact same information.
    body = (
        f"{header}\n"
        f"AlgoOrder #{x.get('algo_order_id')} {x.get('masked') or ''} "
        f"{x.get('symbol') or ''} {x.get('exchange') or ''}: "
        f"{x.get('prior_status')} -> {x.get('new_status')}"
    )
    return title, body, body


def _render_mcp_ping(rec: dict) -> tuple[str, str, str]:
    """An MCP tool call performed an audited action (place/cancel/modify/...).

    2026-11-08 audit fix (item 3) — header (identity + timestamp) is now
    built HERE, not by the producer (`lab.py:_mcp_ping()`), matching
    every other renderer's convention (`_render_deploy_sync`,
    `_render_chase_cancel`, etc.): a renderer builds its own header at
    RENDER time (so the timestamp is current at send time, not log
    time), reading `source_type`/`source_name` back out of the record's
    own `extra` dict rather than trusting a producer-pre-built partial
    header. An MCP tool call has no agent concept at all — it's an
    external-client-triggered PROCESS event — so this always classifies
    `source_type="process", source_name="MCP"` (falling back to that
    literal default only if a producer somehow omits it), with
    `trigger_known=_order_scope_trigger_known(x)` so it never fabricates
    "triggered manually/by {agent}" for a record that carries no real
    trigger key at all.

    2026-10 plain-text reversal: `extra["body"]` is plain text — no
    `_html_to_plain` pass, since there is no markup to decode and a raw
    `<`/`>` in the body (unlikely, but not impossible) would otherwise
    be silently stripped."""
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    body_content = x.get("body") or ""
    header = format_notification_header(
        None, None, source_type=x.get("source_type") or "process",
        source_name=x.get("source_name") or "MCP",
        trigger_known=_order_scope_trigger_known(x),
    )
    full = f"{header}\n{body_content}"
    return "MCP", full, full


def _render_deploy_sync(rec: dict) -> tuple[str, str, str]:
    """dev/main branches or their deploy webhooks have drifted out of sync.

    Also registered as the "generic_notice" renderer (see
    `register_renderer("generic_notice")` below) — this function was
    already a pure (title, body) passthrough with no deploy-sync-
    specific logic, so it's reused as-is for the 2026-10 audit fix that
    migrated 5 background.py alert call sites (gtt_asymmetric,
    oco_double_fire, ticker_recovered, ticker_degraded, visitor_report)
    off the deleted `alert_utils._alert_route()` dispatcher onto the
    log-record + event-agent pipeline every other alert in this codebase
    already uses. Kept under its original "deploy_sync" render key too
    so DEPLOY_SYNC_AGENT's own behaviour is unchanged.

    2026-10-23 fix — raw HTML tags leaking into Telegram/ntfy: the
    `extra["body"]` these 5 call sites supply is sometimes genuinely
    HTML-formatted (e.g. `background.py`'s visitor-report send builds
    `f"<b>Visitors</b>\\n{tg_body}"`), but this renderer used to pass it
    straight through as the plain-text `body` tuple slot with no `tg`
    (HTML) slot at all. `_send_channel` (`out[1]`=body, `out[2]`=tg)
    then fed that raw-HTML string into `_send_telegram_info_html`'s
    `tg or f"<b>{html.escape(title)}</b>\\n{html.escape(body)}"`
    fallback — since `tg` was always `None` here, `html.escape(body)`
    double-escaped the already-literal `<b>` tags into `&lt;b&gt;`,
    which Telegram then displayed as literal angle-bracket text instead
    of bold. ntfy (which reads `body` directly, never `tg`) would show
    the same raw tags verbatim for any future generic_notice caller that
    embeds HTML, even though no current call site triggers it on that
    channel.

    2026-10 plain-text reversal (supersedes the `_html_to_plain` fix
    described above) — every real producer (gtt_asymmetric,
    oco_double_fire, ticker_recovered, ticker_degraded,
    deploy_out_of_sync, visitor_report, user_registered, the unrouted
    catch-all) now builds `extra["body"]` as plain text; visitor_report's
    `<b>Visitors...</b>` wrap and `routes/auth.py`'s `html.escape()`'d
    username/email were the last two HTML-shaped producers and are fixed
    at the source. `body` is used directly for both slots — no
    `_html_to_plain` pass, since running that tag-stripping regex over
    text that is genuinely plain (not just "no tags today") risks
    deleting a literal `<`/`>` in real data.
    """
    x = rec.get("extra") or {}
    title = x.get("title") or "Deploy out of sync"
    body = x.get("body") or ""
    # 2026-11-03, operator: "every alert should be generated by an
    # agent... format... driven by tags" — origin line, same as every
    # other renderer. Only added when the producer actually resolved a
    # real identity — NOT built unconditionally via
    # `format_notification_header(None, None)`, which would render
    # "Agent: manual" here. "Manual" means "a human placed this order",
    # a category that doesn't apply to a system/infra alert like
    # ticker-degraded or deploy-out-of-sync; a missing identity stays
    # header-less (the pre-existing behaviour) rather than showing a
    # misleading label.
    #
    # 2026-11-06 (operator SSOT instruction: "the source is process that
    # generated error... keeping the name as agent is not correct") —
    # also fires when the producer set `source_type`/`source_name`
    # instead of (or alongside) a real agent identity — the 8
    # background-process producers with no known trigger (ticker,
    # deploy-sync, GTT reconciler, OCO watcher, visitor report, user
    # registration) all set these now, never a fake-agent lookup.
    # `trigger_known=False` — none of these producers attach a real
    # `agent_id`/`agent_name` at all, so nothing here is ever "triggered
    # manually"/"triggered by {agent}" — a scheduled or autonomous job
    # has no trigger to report.
    agent_name, agent_id = x.get("agent_name"), x.get("agent_id")
    source_type, source_name = x.get("source_type"), x.get("source_name")
    has_agent_identity = bool(agent_name) and agent_id is not None
    has_process_identity = bool(source_type) and bool(source_name)
    if has_agent_identity or has_process_identity:
        from backend.shared.helpers.alert_utils import format_notification_header
        # 2026-11-08 audit fix (item 4) — this used to hardcode
        # `trigger_known=not has_process_identity`, which is always
        # `False` for every real producer of this renderer (all 8 of
        # them always set `source_type`/`source_name`, so
        # `has_process_identity` is always `True`) — correct for them
        # today, by coincidence, since none happens to also attach a
        # real `agent_id`/`agent_name`. But a hardcoded `False` would
        # silently drop a real trigger for any FUTURE producer that
        # sets BOTH a process identity and a real agent/manual trigger
        # (an agent-invoked `generic_notice`-shaped call) — the exact
        # same bug class `_render_market_status` was already fixed for
        # (see that function's own 2026-11-08 comment). Fixed to the
        # same key-presence check every order-scoped renderer uses:
        # a scheduled/autonomous call with no `agent_id`/`agent_name`
        # key at all still correctly shows no trigger; a future
        # agent-invoked call would show "Source: {process} triggered
        # by {agent}"/"triggered manually" instead of being dropped.
        origin_header = format_notification_header(
            agent_name, agent_id, source_type=source_type, source_name=source_name,
            trigger_known=_order_scope_trigger_known(x),
        )
        body = f"{origin_header}\n{body}"
    return title, body, body


def _render_rich_alert(rec: dict) -> tuple:
    """A threshold ('cycle') agent fired — full rich alert table.

    2026-10 plain-text reversal: `dispatch_payload()`'s `telegram_msg` is
    now plain text, used directly for both slots — no `_html_to_plain`.

    `replay_mode` (2026-10-31, operator: "the alerts should show paper
    and simulation mode explicitly ... wire it") — now also read from
    extras and passed through, so a replay-fired rich alert gets the
    [REPLAY] tag + warning banner dispatch_payload now derives, not
    just the mode_tag this call site already pre-computed.

    2026-12-03 per-triggering-agent channel override (operator: "market
    open and close alerts should not reach email") — `_dispatch_agent()`
    resolves THIS renderer's channels from `agent-alert-rich`'s own
    fixed `_PER_SLUG_OVERRIDES` row (telegram+ntfy+email, always), not
    from whichever OTHER cycle agent actually triggered this record —
    this generic multiplexer renders every cycle agent's alert through
    the SAME 4-tuple, so there was previously no way for one cycle
    agent (e.g. `market-preclose-mcx-v2`) to opt out of a channel
    without changing it for every other one sharing this renderer
    (every loss/expiry/market agent in the system). Returning a 5-tuple
    with `out[4]` set lets `_dispatch_agent()` use THAT instead (its
    per-record channel path, `len(out) > 4`) — see that function's own
    comment. Looked up via `alert_routing.override_for_slug()`, keyed on
    the real triggering agent's own `agent_slug` (set unconditionally
    in `agent_engine.py`'s "Agent [...] alert recorded" log call, the
    exact same record this renderer receives). `None` (no row for this
    slug — the overwhelming majority of cycle agents, by design) falls
    straight through to the plain 4-tuple, so every agent WITHOUT an
    explicit opt-out row (every loss/expiry agent included) keeps
    today's exact behavior unchanged.
    """
    from backend.shared.helpers.alert_utils import dispatch_payload
    from backend.api.algo import alert_routing
    x = rec.get("extra") or {}
    p = dispatch_payload("alert", x["ist_display"], x["tg_table"], x["email_table_html"],
                         x["subject_detail"], sim_mode=bool(x.get("sim_mode")),
                         mode_tag=x.get("mode_tag") or "",
                         agent_name=x.get("agent_name"), agent_id=x.get("agent_id"),
                         replay_mode=bool(x.get("replay_mode")))
    base = (p["title"], p["telegram_msg"], p["telegram_msg"], (p["email_subject"], p["email_html"]))
    trig_channels = alert_routing.override_for_slug(x.get("agent_slug"))
    if trig_channels is not None:
        return base + (trig_channels,)
    return base


def _render_summary(rec: dict) -> tuple:
    """Open/close market performance summary. Plain text (2026-10
    reversal) — see `_render_rich_alert`'s docstring.

    2026-10-31 fix (operator: "the alerts should show paper and
    simulation mode explicitly ... base code for all alerts") — used to
    hardcode `sim_mode=False, mode_tag=""` unconditionally, so a summary
    fired by the `send_summary` DSL action inside a sim/replay cycle
    (background.py's own scheduled summary never sets these — always a
    real market-hours cron task) carried no distinguishing tag at all.
    Now reads the real flags `send_summary()` writes into the record's
    extras and lets `dispatch_payload` derive the tag/banner itself.

    2026-11-03 fix (operator: "every alert should be generated by an
    agent... format... driven by tags") — used to call `dispatch_payload`
    with no `agent_name`/`agent_id` at all (CLAUDE.md's old "Deliberate
    exception — agent-less summaries"), so this was the one alert type
    with no "Alert: {name} (#{id})" header. Now reads the real identity
    `send_summary()` writes into the record's extras — the real firing
    agent's identity when sent via the `send_summary` DSL action,
    mirroring `_render_rich_alert`'s own `agent_name`/`agent_id`
    threading exactly.

    2026-11-06 (operator SSOT instruction) — the market-close cron
    task's own summary ("Market summary") is a genuinely un-caused
    scheduled job, not an agent action; `send_summary()` now writes
    `source_type`/`source_name` for that path instead of a fake agent
    id. `None` (neither pair resolved) degrades to the pre-existing
    header-less rendering, same as before this fix.
    """
    from backend.shared.helpers.alert_utils import dispatch_payload
    x = rec.get("extra") or {}
    p = dispatch_payload(x["msg_type"], x["ist_display"], x["tg_table"], x["email_table_html"],
                         x["subject_detail"], sim_mode=bool(x.get("sim_mode")),
                         replay_mode=bool(x.get("replay_mode")),
                         agent_name=x.get("agent_name"), agent_id=x.get("agent_id"),
                         source_type=x.get("source_type"), source_name=x.get("source_name"))
    return p["title"], p["telegram_msg"], p["telegram_msg"], (p["email_subject"], p["email_html"])


def _render_breach(rec: dict) -> tuple:
    """An agent-engine cycle took longer than its breach threshold."""
    x = rec.get("extra") or {}
    return (x.get("agent_name") or "", x.get("ntfy_body") or "", x.get("telegram_body") or "",
            (x.get("email_subject") or "", x.get("email_body") or ""), list(x.get("channels") or []))


def _render_market_status(rec: dict) -> tuple:
    """Daily 05:35 IST NSE/MCX market open-or-closed status report
    (2026-11-03 log+agent conversion of `send_market_status`).

    Plain `(title, body, tg)` passthrough, same shape as
    `_render_deploy_sync` — 2026-11-05 simplification: this used to also
    return a per-record `out[4]` channel list, because Telegram-always/
    ntfy-if-open was content-conditional and `alert_routing.py`'s static
    per-agent resolution couldn't express it. The 2026-11-04 channel-
    routing audit removed that conditionality (the same fixed set —
    log, telegram, email — fires every day now), so
    `MARKET_STATUS_ALERT_AGENT`'s own static `events` list is the SSOT
    for channels again, resolved the normal way by `_dispatch_agent()`.
    Returning a plain 3-tuple (not a 5-tuple with an empty channels
    list) matters: `_dispatch_agent` reads `out[4]` whenever
    `len(out) > 4`, so a stray empty list there would have suppressed
    every channel instead of falling back to `agent_channels`.
    """
    x = rec.get("extra") or {}
    title = x.get("title") or "Market Status"
    body = x.get("body") or ""
    agent_name, agent_id = x.get("agent_name"), x.get("agent_id")
    # 2026-11-06 (operator SSOT instruction) — also fires when the
    # producer sets `source_type`/`source_name` instead of a fake-agent
    # identity (step 4 migration: "Market status report" is a scheduled,
    # autonomous job with no known trigger, so `trigger_known=False`
    # whenever `source_type` applies — see `_render_deploy_sync`'s own
    # comment for why this must be conditional, not unconditional).
    source_type, source_name = x.get("source_type"), x.get("source_name")
    has_agent_identity = bool(agent_name) and agent_id is not None
    has_process_identity = bool(source_type) and bool(source_name)
    if has_agent_identity or has_process_identity:
        from backend.shared.helpers.alert_utils import format_notification_header
        # 2026-11-08 fix (found by the background.py/action_send_market_
        # status.py sibling fix going inert) — this producer ALWAYS sets
        # source_type/source_name, so `has_process_identity` is always
        # True and `trigger_known=not has_process_identity` was always
        # False. That silently dropped a real `agent_id`/`agent_name`
        # the producer DID attach (an agent-invoked `send_market_status()`
        # call) — `_source_extra()` only forwards those keys into
        # `resolve_source()` when `trigger_known=True`. Fixed to the
        # same key-presence check every order-scoped renderer in this
        # file already uses (`_order_scope_trigger_known`): the
        # scheduled cron call (no agent_id/agent_name keys at all) still
        # correctly shows no trigger; an agent-invoked call now shows
        # "Source: Market status report triggered by {agent}".
        origin_header = format_notification_header(
            agent_name, agent_id, source_type=source_type, source_name=source_name,
            trigger_known=_order_scope_trigger_known(x),
        )
        body = f"{origin_header}\n{body}"
    return title, body, body


def _render_agent_close_hold(rec: dict) -> tuple:
    """A newly-staged AGENT_CLOSE hold
    (`actions_live.py:_al_send_agent_close_hold_alert`) — a
    `require_release` agent's `close_position` staged for operator
    review instead of placed live.

    2026-11-08 audit fix (item 4) — the header (identity + timestamp)
    is built HERE now, not by the producer
    (`actions_live.py:_al_agent_close_hold_message`), which used to
    discard the timestamp via `.splitlines()[0]`. This is agent-scoped
    (a `require_release` hold always has a real firing Agent row — the
    `agent_id`/`agent_name` the producer already logs alongside
    `body`), so the header is built unconditionally, same convention as
    `_render_order_cancelled`'s "every order/agent alert always shows
    who" pattern. Channel selection comes from
    `alert_routing.resolve_channels()`'s per-slug override for
    `agent-close-hold-alert`, resolved the normal way by
    `_dispatch_agent()` — not a per-record `out[4]` override (2026-11
    channel-authoring retirement; this alert used to route through the
    now-retired generic `ACTION_NOTIFY_AGENT`/`_render_action_notify`,
    which carried its own hardcoded channel list).
    """
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    title = x.get("title") or "Agent close held"
    header = format_notification_header(x.get("agent_name"), x.get("agent_id"))
    body_content = x.get("body") or ""
    body = f"{header}\n{body_content}"
    return title, body, body


def _render_broker_login_blocked(rec: dict) -> tuple:
    """A broker login cooloff escalated to its own worst tier (F3,
    2026-11-20 incident — ZG0790's Kite login was blocked by a Zerodha
    CAPTCHA challenge for ~8.5 hours). Producer: `backend/brokers/
    connections.py:KiteConnection._attempt_login_with_cooloff()`.

    Dedicated renderer, NOT the generic `generic_notice`
    (`_render_deploy_sync`) — that renderer reads its body from
    `extra["body"]`, which this producer does not set (it is owned by
    the broker layer, a separate parallel change, and carries the real
    Zerodha error text baked into the LOG MESSAGE itself, not a
    separate `body` extra key). Using `generic_notice` here would have
    rendered an empty body with a generic "Deploy out of sync" title —
    confirmed by running the real producer shape through it before this
    fix. `rec["message"]` (the real formatted `%s`-substituted log
    line, via `row_for()`/`tags_for()`) already carries the account,
    the cooloff duration, and the Zerodha error text — it is NOT
    re-masked here, because the central `_AccountMaskFilter`
    (`log_store.py`, wired into `get_logger()`) already masked the
    account code at enqueue time, and `mask_account()` is not
    idempotent (re-masking an already-masked `Z#####` would corrupt it
    further — see CLAUDE.md's "Double-mask guard").

    No `agent_id`/`agent_name` in `extra` (a background connection-layer
    process, not an agent action) — `trigger_known=_order_scope_
    trigger_known(x)` resolves to False here, so the header reads
    `Source: Broker login` with no fabricated "triggered..." phrase,
    same convention as `_render_market_status`/`_render_deploy_sync`
    for a genuinely agent-less system/process event.
    """
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    header = format_notification_header(
        x.get("agent_name"), x.get("agent_id"),
        source_type=x.get("source_type") or "process",
        source_name=x.get("source_name") or "Broker login",
        trigger_known=_order_scope_trigger_known(x),
    )
    msg = clean_message(rec.get("message") or "")
    body = f"{header}\n{msg}"
    return "Broker login blocked", body, body


def _render_order_cancelled(rec: dict) -> tuple:
    """A postback CANCELLED alert (2026-11-03 log+agent conversion of
    `orders.py:_opp_send_cancel_alert` — Wave 3, final wave, of the
    alert-agent audit).

    This alert is ORDER-scoped — "who placed this order: manual or
    which agent" is always a meaningful question here (unlike
    `_render_market_status`/`_render_deploy_sync`'s genuinely agent-less
    system/infra events) — so, matching `_render_chase_cancel`/
    `_render_gtt_not_accepted`'s own unconditional pattern,
    `format_notification_header()` is called EVERY time, never gated on
    identity being present: `resolve_origin()` already degrades a
    `None` agent_id to the literal "Agent: manual" line, the system-wide
    invariant that an order alert's origin is never silently omitted
    (2026-10 operator requirement: "make sure it has agent info in the
    beginning... if it is not by agent, add manual").

    2026-11 channel-authoring retirement — this used to return its own
    dynamic `out[4]` channel-override list (the producer embedded a
    hardcoded `extra['channels']` literal). Now a plain passthrough
    tuple, same shape as `_render_market_status`: channel selection
    comes from `alert_routing.resolve_channels()`'s per-slug override
    for `order-cancelled-alert`, resolved the normal way by
    `_dispatch_agent()`. The real routing (urgent ntfy + forced email,
    or dropped entirely) still comes from the SAME
    `extra['action_required']` binary gate
    `_apply_action_required_ntfy_gate`/`_apply_action_required_email_
    gate` already apply to every other action-required alert in this
    codebase.
    """
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    title = x.get("title") or "Order cancelled"
    # 2026-11-06 — "Source: postback triggered manually/by {agent}"
    # replaces the plain "Agent: {origin}" label. The chase-own-requote
    # case never reaches this renderer at all (filtered out at the
    # producer, `orders.py:_opp_send_cancel_alert`), so every firing
    # here genuinely IS a postback-observed cancel. `agent_id`/
    # `agent_name` threading is unchanged. `source_type`/`source_name`
    # are read from the producer's own extra dict, so the trailing
    # `#<process>` tag can never disagree with the header.
    origin_header = format_notification_header(
        x.get("agent_name"), x.get("agent_id"),
        source_type=x.get("source_type") or "process",
        source_name=x.get("source_name") or "postback",
        trigger_known=_order_scope_trigger_known(x),
    )
    body = f"{origin_header}\n{x.get('body') or ''}"
    return title, body, body


def _render_gtt_not_accepted(rec: dict) -> tuple[str, str, str]:
    """A placed GTT was not accepted by the broker (status mismatch).

    Returns `tg=body` explicitly (2026-11-05 fix — see `_render_fill`'s
    own comment for the bug class)."""
    from backend.shared.helpers.date_time_utils import timestamp_display
    from backend.shared.helpers.alert_utils import format_notification_header
    from backend.shared.helpers.utils import mask_account_in_text
    x = rec.get("extra") or {}
    # 2026-11-06 — "Source: template attach triggered manually/by
    # {agent}" replaces the plain "Agent: {origin}" label (this is the
    # same GTT-placement step `partial_gtt` covers, verifying ANY exit
    # leg — TP/SL, not specifically the wing). `agent_id` threading is
    # unchanged. `source_type`/`source_name` are read from the
    # producer's own extra dict (`template_attach.py` sets them
    # alongside `agent_id` on both gtt_not_accepted branches), so the
    # trailing `#<process>` tag can never disagree with the header.
    origin_header = format_notification_header(
        None, x.get('agent_id'), ist_display=timestamp_display(),
        source_type=x.get('source_type') or "process",
        source_name=x.get('source_name') or "template attach",
        trigger_known=_order_scope_trigger_known(x),
    )
    # 2026-10 notification-masking audit: `reason` is free-caller text that
    # can embed a raw broker account code — scrub as defense-in-depth.
    reason = mask_account_in_text(str(x.get('reason'))) if x.get('reason') is not None else x.get('reason')
    body = (
        f"{origin_header}\n"
        f"{x.get('symbol')} {x.get('label')} GTT {x.get('gtt_id')}: {reason}"
    )
    return "GTT not accepted at broker", body, body


def _render_error(rec: dict) -> tuple[str, str, str]:
    """An ERROR+ log line was written somewhere in the app.

    2026-11-06 rebuild (operator: "the source is process that generated
    error... keeping the name as agent is not correct") — this renderer
    is NOT order-scoped (a generic ERROR+ log line, from anywhere in the
    app, rarely carries an `agent_id` in its `extra` dict). Its source
    identity is now the record's own logger name — the PROCESS that
    logged it, not "manual" — derived via `_error_catch_all_extra()`,
    the SAME helper `_agent_tag_line()`/`_agent_pill_html()` use for
    this exact render key, so the header's process name and the
    trailing `#<process>` tag can never disagree. `trigger_known` is
    computed from whether the record's own `extra` actually carries an
    `agent_id`/`agent_name` KEY — almost never true for a bare
    `logger.error()` call, so this renders with no "triggered..."
    phrase at all by default. A future caller that DOES attach a real
    `agent_id` gets a "triggered by {agent}"/"triggered manually"
    phrase for free, via `resolve_source()`'s own branch 1 — never a
    claim that the error was literally caused by a manual order when
    nothing is actually known.

    The log message is the body's only content (operator: "the
    process's own log message is the central message of the alert") —
    the old generic "RamboQuant error" filler line and the separate,
    now-redundant full-logger-name body line are both DROPPED, not
    deferred: the header above already carries the process name.

    2026-11-08 audit fix (item 8) — this used to call
    `format_notification_header()`, keep only its FIRST line
    (`.splitlines()[0]`), then separately compute its own `ts` via a
    second `timestamp_display()` call and splice it back in with an
    extra blank line before the message — the only renderer in this
    file with that stray blank line, and a pointless re-derivation of
    the exact dual-tz string the header function already computes
    internally. Simplified to call the header once and use its FULL
    output (both lines), then append the message with a single `\n`,
    matching every other renderer's convention (e.g.
    `_render_order_correction`)."""
    from backend.shared.helpers.utils import mask_account_in_text
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    name = (rec.get("logger") or "").rsplit(".", 1)[-1] or "unknown"
    has_trigger_key = "agent_id" in x or "agent_name" in x
    msg = clean_message(mask_account_in_text(rec.get("message") or "") or "")
    repeats = rec.get("repeats") or 0
    suffix = f" (+{repeats} repeats)" if repeats else ""
    header = format_notification_header(
        x.get("agent_name"), x.get("agent_id"),
        source_type="error", source_name=name, trigger_known=has_trigger_key,
    )
    body = f"{header}\n{msg}{suffix}"
    return "RamboQuant error", body, body


def register_renderer(name: str):
    def deco(fn):
        RENDERS[name] = fn
        return fn
    return deco


register_renderer("fill")(_render_fill)
register_renderer("error")(_render_error)
register_renderer("chase_cancel")(_render_chase_cancel)
register_renderer("partial_gtt")(_render_partial_gtt)
register_renderer("template_attach")(_render_template_attach)
register_renderer("order_failure")(_render_order_failure)
register_renderer("template_guard")(_render_template_guard)
register_renderer("template_attach_fail")(_render_attach_fail)
register_renderer("mcp_ping")(_render_mcp_ping)
register_renderer("deploy_sync")(_render_deploy_sync)
register_renderer("generic_notice")(_render_deploy_sync)
register_renderer("rich_alert")(_render_rich_alert)
register_renderer("summary")(_render_summary)
register_renderer("breach")(_render_breach)
register_renderer("market_status")(_render_market_status)
register_renderer("agent_close_hold")(_render_agent_close_hold)
register_renderer("order_cancelled")(_render_order_cancelled)
register_renderer("broker_login_blocked")(_render_broker_login_blocked)
register_renderer("gtt_not_accepted")(_render_gtt_not_accepted)
register_renderer("order_correction")(_render_order_correction)


# `_send_ntfy` / `_send_telegram_html` RELOCATED to
# backend/api/algo/grammar_tokens/channel_ntfy.py /
# grammar_tokens/channel_telegram.py (Wave 1, DSL-token-unification plan,
# Part B — channels). Imported immediately below so `CHANNELS` captures
# the identical function objects, and so every existing
# `patch.object(event_agents, "_send_ntfy", ...)` /
# `event_agents._send_telegram_html` call site is unchanged.
from backend.api.algo.grammar_tokens.channel_ntfy import _send_ntfy  # noqa: E402
from backend.api.algo.grammar_tokens.channel_telegram import _send_telegram_html  # noqa: E402


def _render_key(agent) -> str | None:
    for action in agent.actions or []:
        if isinstance(action, dict) and action.get("type") == "render":
            return action.get("render")
    return None


def _channel_enabled(capability: str | None) -> bool:
    if capability is None:
        return True
    from backend.shared.helpers.utils import is_enabled
    return is_enabled(capability)


def resolve_email_recipients(recipients) -> list[str]:
    """'alert' (default) is the current alert list. A list is explicit addresses; anything without '@' is dropped."""
    from backend.shared.helpers.alert_utils import get_alert_recipients
    if recipients in (None, "alert"):
        return list(get_alert_recipients())
    if isinstance(recipients, (list, tuple)):
        return [a for a in recipients if isinstance(a, str) and "@" in a]
    return []


# `_send_email_channel` / `_send_telegram_info_html` /
# `_send_telegram_deploy_html` / `_send_log_channel` RELOCATED to
# backend/api/algo/grammar_tokens/channel_email.py / channel_telegram_info.py
# / channel_telegram_deploy.py / channel_log.py (Wave 1, DSL-token-
# unification plan, Part B — channels). `channel_email.py` imports
# `resolve_email_recipients` back from THIS module lazily (inside its own
# function body) to avoid a circular import, since this import statement
# runs at `event_agents.py`'s own module-load time.
from backend.api.algo.grammar_tokens.channel_email import _send_email_channel  # noqa: E402
from backend.api.algo.grammar_tokens.channel_telegram_info import _send_telegram_info_html  # noqa: E402
from backend.api.algo.grammar_tokens.channel_telegram_deploy import _send_telegram_deploy_html  # noqa: E402
from backend.api.algo.grammar_tokens.channel_log import _send_log_channel  # noqa: E402


CHANNELS = {
    "ntfy": ("ntfy", _send_ntfy),
    "telegram": ("telegram", _send_telegram_html),
    "telegram_info": (None, _send_telegram_info_html),
    # Dedicated deploy-alerts Telegram bot/chat — see
    # `_send_telegram_deploy_html`'s own docstring. No separate
    # capability gate (`None`, matching `telegram_info`'s own entry) —
    # `_send_telegram()` itself already gates on the `telegram`
    # capability internally.
    "telegram_deploy": (None, _send_telegram_deploy_html),
    "email": ("mail", _send_email_channel),
    "log": (None, _send_log_channel),
}


def _gate_spec(agent) -> bool:
    return any(isinstance(a, dict) and a.get("type") == "render" and a.get("gate")
               for a in agent.actions or [])


def _gate_passes(agent, rec: dict, gated: bool) -> dict | None:
    """Apply the agent's repeat gate. Returns the record to render, or None to skip it."""
    if not gated:
        return rec
    from backend.shared.helpers.utils import mask_account_in_text
    gate_key = f"{rec.get('logger')}|{clean_message(mask_account_in_text(rec.get('message') or '') or '')}"
    repeats = _get_gate().decide(gate_key, alert_now=bool((rec.get("extra") or {}).get("alert_now")))
    return None if repeats is None else {**rec, "repeats": repeats}


# ── Action-agent / alert-agent tag (2026-10-31) ─────────────────────────
# Operator: "action agent take actions... alert agent... sends the
# notification... so the alert should have action agent name, as well
# alert agent names... add action agent name, and alert agent name in
# the alert... this should be ssot functionality".
#
# `format_notification_header()`'s existing "Agent: {origin}" line
# already identifies the ACTION agent (who did the thing — "manual" or
# a real agent name) and is left completely unchanged here. What was
# missing: which ALERT agent actually dispatched this notification —
# that identity existed only as internal DB bookkeeping
# (`agent.slug`/`agent.name`), never in the rendered text. Both values
# are appended as a trailing tag/pill row, built ONCE here (the one
# place every channel already funnels through, with both `agent` — the
# dispatching alert-agent — and `rec` — the record carrying the real
# action-agent's `agent_id`/`agent_name` extras — in scope) rather than
# re-derived in every individual renderer.


def _alert_agent_source_slug(agent, rec: dict) -> str:
    """The real dispatching alert-agent's short label.

    Prefers `ALERT_EVENT_DISPATCH[alert_event]['source_slug']` — the
    ORIGINAL (now-retired) detector agent's own slug, e.g.
    'chase-cancel-alert' — over `agent.name`/`agent.slug` directly.
    Without this, the 3 generic post-collapse channel agents
    (`alert-channel-telegram`/`-ntfy`/`-email`) would each show their
    own generic name ("Alert channel: Email") when independently
    dispatching the SAME record to their one channel — three different,
    less meaningful labels for what is really one alert. `source_slug`
    is read, never retyped (same convention `ALERT_EVENT_DISPATCH`
    itself is built with), so all 3 channel agents resolve to the
    identical, original detector name. The 7 agents that stayed
    dedicated post-collapse (`agent-alert-rich`, `cycle-breach-alert`,
    etc.) have no `alert_event`/no table entry and fall through to
    this function's own fallback — already the real dispatching agent.

    2026-11-06 fix (operator live report: "I see something like _rich
    in agent name and tag. It does not look appropriate.") — the
    fallback used to prefer `agent.slug` over `agent.name`. For
    RICH_ALERT_AGENT (slug "agent-alert-rich") every real breach alert
    — e.g. the loss-guard alert the operator was looking at — showed a
    trailing `#agent_alert_rich` tag: an internal/kebab-case
    implementation detail, not something an operator recognizes as
    meaningful. `Agent.name` ("Agent alert" for this row) is the
    column this codebase already documents as "the human-readable
    display name shown in alerts" (see `models.py`'s own `Agent.name`
    comment) — it is the correct field to read for anything rendered
    into an alert, slug is for URLs/API paths/condition references.
    Preferring name here therefore applies uniformly to every one of
    the 7 dedicated agents (all of which already carry a short,
    human-readable `name`, e.g. "Cycle breach", "Deploy out of sync"),
    not a one-off rename of this single agent's slug — a slug rename
    would ripple into `alert_routing.py`'s per-slug overrides and every
    test keying on it, for no benefit. `ALERT_EVENT_DISPATCH`'s own
    `source_slug` branch above is untouched; a collapsed event still
    shows its retired detector's slug (e.g. `#chase_cancel_alert`).
    """
    extra = rec.get("extra") or {}
    alert_event = extra.get("alert_event")
    if alert_event:
        entry = ALERT_EVENT_DISPATCH.get(alert_event)
        if entry and entry.get("source_slug"):
            return str(entry["source_slug"])
    return str(getattr(agent, "name", None) or getattr(agent, "slug", None) or "alert")


def _tag_token(value: "str | None") -> str:
    """Hashtag/pill-safe token: word characters + underscore only,
    lowercase. Telegram's hashtag entity only recognises `[A-Za-z0-9_]+`
    after `#` — a raw kebab-case slug ('chase-cancel-alert') would
    render as the real hashtag '#chase' followed by plain, untapped
    text '-cancel-alert'. Converting every other character to an
    underscore keeps the whole value as one real, tappable tag."""
    import re
    token = re.sub(r"[^0-9a-zA-Z]+", "_", str(value or "")).strip("_").lower()
    return token or "unknown"


def _order_scope_trigger_known(x: dict) -> bool:
    """Whether an order-scoped renderer's own `extra` dict genuinely
    carries a trigger KEY (`agent_id` or `agent_name`), not merely a
    non-None VALUE after `.get()` has already collapsed "key absent"
    and "key present but None" into the same thing. Every order-scoped
    renderer passes this to `format_notification_header(...,
    trigger_known=...)` explicitly — `format_notification_header`'s own
    `trigger_known` default (`True`) is correct ONLY for callers that
    always intend "whatever I pass IS the known answer" (every
    pre-existing caller); an order-scoped renderer must instead mirror
    the SAME key-presence check `resolve_source()`/`_agent_tag_line()`
    apply to the record's raw `extra` dict, so a producer that
    genuinely omits both keys renders "no known trigger" in the header
    exactly as it does in the trailing tag — never "triggered manually"
    in one place and no action tag in the other."""
    return "agent_id" in x or "agent_name" in x


def _error_catch_all_extra(rec: dict) -> dict:
    """The `resolve_source()`-shaped `extra` dict for the ERROR_AGENT
    catch-all — the ONE render path whose source identity isn't carried
    in the record's own `extra` dict at all, but derived from the
    record's logger name (a bare `logger.error()`/`.critical()` call
    almost never carries `source_type`/`source_name`; see
    `_render_error()`'s own docstring).

    Called identically by `_render_error()` (header) and
    `_agent_tag_line()`/`_agent_pill_html()` (tags) — gated in both
    places on the SAME deterministic signal, `_render_key(agent) ==
    "error"` (never a level/content heuristic, which could misfire for
    some other agent's own ERROR-level record that already carries a
    real `agent_id`). Both call sites end up deriving from the same
    `rec['logger']`/`rec['extra']` fields regardless of whether they see
    the original `rec` or `_gate_passes()`'s repeat-annotated shallow
    copy — that copy only adds a `repeats` key, so `logger`/`extra`
    always agree between the two."""
    extra = rec.get("extra") or {}
    name = (rec.get("logger") or "").rsplit(".", 1)[-1] or "unknown"
    return {**extra, "source_type": "error", "source_name": name}


def _tag_source_extra(agent, rec: dict) -> dict:
    """The `extra` dict `resolve_source()` should resolve against for
    THIS agent/record pair — the ERROR_AGENT catch-all derives its
    source identity from the logger name (see `_error_catch_all_extra`);
    every other agent's tags are built from the record's own `extra`
    dict directly, exactly matching what that record's own renderer
    used to build its header.

    Deliberately does NOT call `_render_key(agent)` — that function
    assumes `agent.actions` exists, which several minimal test doubles
    (and any future caller building a bare agent stand-in) don't carry.
    `getattr(..., None) or []` degrades to "not the error renderer"
    rather than raising."""
    actions = getattr(agent, "actions", None) or []
    is_error_agent = any(
        isinstance(a, dict) and a.get("type") == "render" and a.get("render") == "error"
        for a in actions
    )
    if is_error_agent:
        return _error_catch_all_extra(rec)
    return rec.get("extra") or {}


def _level_tag_for(rec: dict) -> "str | None":
    """The 4th trailing-tag slot — the record's own log level
    ("info"/"warning"/"error"/"critical"/"debug"). `tags_for()`
    (`log_store.py`) always stamps the level as the FIRST element of a
    real record's `tags` list, but `rec['level']` is read directly
    instead of `rec['tags'][0]` — a hand-built record that doesn't
    preserve that positional convention (several exist in this
    codebase's own test fixtures) would otherwise silently show the
    wrong tag; `level` is the one field every dispatch-ready record
    carries unconditionally (it's what `evaluate()`'s own min_level
    matching already depends on)."""
    level = rec.get("level")
    if level:
        return str(level).lower()
    tags = rec.get("tags") or []
    return str(tags[0]) if tags else None


def _dedup_source_labels(labeled: "list[tuple[str, str | None]]") -> "list[tuple[str, str]]":
    """Drop any `None` label and any later label whose TAG TOKEN matches
    one already kept — the generalized form of the by-string dedup
    `_agent_tag_line` used to apply only to its 2 original slots, now
    covering all 4 (action, process, alert, level) in the operator's
    stated order. Comparison is by tag-token (not the raw readable
    string) so "Manual" and "manual" still collapse, matching the
    pre-existing dedup's own semantics."""
    seen: set[str] = set()
    out: "list[tuple[str, str]]" = []
    for key, value in labeled:
        if value is None:
            continue
        token = _tag_token(value)
        if token in seen:
            continue
        seen.add(token)
        out.append((key, value))
    return out


def _resolve_tag_labels(agent, rec: dict) -> "list[tuple[str, str]]":
    """The 4 independent label slots for ONE record, in the operator's
    stated order (action/manual, process, alert-agent, log-level),
    deduped and with the by-id special case applied. Shared by
    `_agent_tag_line` (hashtag form) and `_agent_pill_html` (readable
    badge form) so the two can never disagree.

    2026-11-06 (operator: "this is ssot. the alert agent framework
    should use this") — `resolve_source()` is the SAME function every
    header in the system now resolves through; the action/process
    labels here are never a second, independent resolution of what a
    record's own renderer already decided.

    By-id special case (2026-11-06 amendment, pre-existing behavior
    preserved) — a system/scheduled alert that stamps its OWN agent_id
    as the record's action-agent identity (e.g. market status) would
    otherwise show two near-identical tags for the same agent
    (`resolve_origin` reads `agent_name`, `_alert_agent_source_slug`
    reads `.slug`) — plain string-equality dedup can't catch that, since
    the two source FIELDS differ. When the record's own `agent_id`
    equals the dispatching agent's real id, only the alert-agent's tag
    (the more specific, stable identifier) is kept — the action slot is
    dropped outright, not merely deduped against the alert slot."""
    from backend.shared.helpers.alert_utils import resolve_source
    extra = _tag_source_extra(agent, rec)
    _label_word, _label_sentence, process_label, action_label = resolve_source(extra)
    action_agent_id = extra.get("agent_id")
    if (action_agent_id is not None
            and action_label is not None
            and action_agent_id == getattr(agent, "id", None)):
        action_label = None
    alert_label = _alert_agent_source_slug(agent, rec)
    level_label = _level_tag_for(rec)
    return _dedup_source_labels([
        ("action", action_label), ("process", process_label),
        ("alert", alert_label), ("level", level_label),
    ])


def _agent_tag_line(agent, rec: dict) -> str:
    """Trailing plain-text tag line for Telegram/ntfy:
    '#<action> #<process> #via_<alert> #<level>' — any slot that
    doesn't apply to this record is omitted, never blanked/placeholder'd.

    2026-11-05 live fix (operator: "same tag is repeating multiple
    places. show only unique tags in alerts") — the action-agent and
    alert-agent tokens can genuinely resolve to the same value (e.g.
    both "manual", or a real agent that is also its own dispatching
    alert agent). Deduped so a record never shows "#x #x" — the second,
    redundant copy is dropped rather than the first, so tag order
    (action, process, alert, level) is preserved among whichever remain.
    Dedup compares the RAW label (inside `_resolve_tag_labels`), before
    the `via_` prefix below is applied, so it is unaffected by this
    prefix — "Manual" vs "manual" still collapses the same way it did
    before 2026-11-08.

    2026-11-06 — rebuilt around `resolve_source()`'s 4 independent slots
    (see `_resolve_tag_labels`'s own docstring for the by-id special
    case this generalizes from 2 positions to 4).

    2026-11-08 audit fix (item 10, operator: "add action agent name, and
    alert agent name in the alert... this should be ssot functionality")
    — the alert-agent slot's own hashtag is now prefixed `via_`
    (`#via_<slug>` instead of a bare `#<slug>`), so a reader can tell at
    a glance which tag is "who/what caused this" (action/process) vs.
    "which agent actually SENT this" (alert agent) — previously
    visually indistinguishable from the other three bare hashtags."""
    tokens = [
        (f"via_{_tag_token(label)}" if key == "alert" else _tag_token(label))
        for key, label in _resolve_tag_labels(agent, rec)
    ]
    return " ".join(f"#{t}" for t in tokens)


# 2026-11-08 audit fix (item 10) — explicit, human-readable labels for
# the email pill row. Deliberately narrow: ONLY the alert-agent slot's
# label changes (to "Alert agent", distinct from the action-agent's
# "Agent:" and process' "Source:" labels this codebase already uses
# elsewhere for the exact same two concepts). "action"/"process"/
# "level" keep their existing lowercase literal labels — relabeling
# those too was not asked for and risks silently drifting from a
# convention nothing else in this function enforces.
_ALERT_SLOT_PILL_LABEL = "Alert agent"


def _agent_pill_html(agent, rec: dict) -> str:
    """Trailing HTML pill row for email — the same 4 values
    `_agent_tag_line` shows, rendered as their ORIGINAL readable form
    (not the underscored tag token — email has no hashtag constraint,
    so the readable form reads better), as small inline-styled badges.
    Inline `style=` only — email clients strip `<style>` blocks and
    external CSS, so this can't reuse the app's own `.algo-status-pill`
    class.

    2026-11-08 audit fix (item 10) — the alert-agent pill now carries
    its own explicit "Alert agent: {name}" label (via
    `_ALERT_SLOT_PILL_LABEL`), visually distinct from the bare `alert:`
    label it showed before — see that constant's own comment for why
    the other three slots are deliberately left as-is."""
    pill_style = (
        "display:inline-block;padding:2px 8px;margin:2px 4px 2px 0;"
        "border-radius:10px;background:#eef1f5;color:#44546a;"
        "font-size:12px;font-family:monospace;"
    )
    badges = "".join(
        f'<span style="{pill_style}">'
        f'{_ALERT_SLOT_PILL_LABEL if key == "alert" else key}: {html.escape(label)}</span>'
        for key, label in _resolve_tag_labels(agent, rec)
    )
    return f'<div style="margin-top:10px">{badges}</div>'


def _log_channel_send_trace_skipped(ch: dict, agent, capability) -> None:
    """2026-11-18 TEMPORARY audit-only diagnostic trace (see the
    send-attempt trace helpers below for the full rationale) — a
    capability gate drops this send with no trace anywhere today.
    Logged through `_EVENTS_LOGGER` (captured by `log_events`), never
    this module's own skip-listed `_logger` (see that variable's
    module-level comment). No `tags`/`alert_event` kwarg is set, so
    this line can never itself be classified alert-shaped
    (`_looks_alert_shaped()`) or match a real agent condition — it is
    pure diagnostic tracing, remove once the live-audit question it was
    added for is answered.

    Extracted verbatim from `_send_channel`'s own capability-gate-skip
    branch (2026-11-18, radon CC gate) — zero behavior change, same
    swallow-all-exceptions try/except as before, just relocated so this
    function's own `except` no longer counts against `_send_channel`'s
    cyclomatic complexity."""
    try:
        _EVENTS_LOGGER.info(
            "channel-send-trace skipped (capability gate off) channel=%s "
            "agent=%s capability=%s",
            ch.get("channel"), getattr(agent, "slug", None), capability,
        )
    except Exception:
        pass


def _log_channel_send_trace_outcome(
    ch: dict, agent, rec: "dict | None", success: bool,
    *, error: "Exception | None" = None, result=None,
) -> None:
    """2026-11-18 TEMPORARY audit-only diagnostic trace (live audit
    found 2 genuine CRITICAL `conn`-process records matching
    ERROR_AGENT's catch-all with nothing to explain a skip, but
    `kind='event'` agents like ERROR_AGENT write no `AgentEvent` row —
    the only observable effect is the real outbound send itself, which
    left no queryable trace either way). Logged through
    `_EVENTS_LOGGER` (`backend.api.algo.events`, captured by
    `LogStoreHandler`/`log_events`), deliberately NOT this module's own
    skip-listed `_logger` (see that variable's module-level comment —
    a skip-listed logger would make this trace invisible to exactly
    the DB-level audit it exists to support). Both lines are plain
    INFO/WARNING with no `tags`/`alert_event` kwarg, so neither can
    itself be classified alert-shaped (`_looks_alert_shaped()` needs a
    known alert tag from `_known_alert_tags()`, and `tags_for()` only
    auto-stamps the "error" tag for ERROR/CRITICAL — WARNING never
    does) or match a real agent condition — this cannot recursively
    re-enter the dispatch pipeline. All correlation fields are in the
    message text (never in `extra`), so `_AccountMaskFilter` masks the
    embedded exception text the same as any other record.

    Note for whoever reads this during the audit: a successful send
    returning without raising is NOT proof of delivery —
    `alert_utils`'s/`channel_*.py`'s own low-level senders have their
    own internal try/except and log through their own skip-listed
    logger, so a real delivery failure there (e.g. a non-2xx HTTP
    response) does not necessarily raise here. The success trace only
    answers "did `_send_channel` itself see an exception", worded
    "send-returned", not "delivered". Genuinely temporary — remove once
    the audit question is answered.

    Extracted verbatim from `_send_channel`'s own FAILED/send-returned
    trace blocks (2026-11-18, radon CC gate) — `success` picks which of
    the two original log lines to emit; every field is still computed
    inside this function's own swallow-all-exceptions try/except,
    exactly as it was computed inside each original inline block, so a
    malformed `rec` still can never raise out into `_send_channel`
    itself. Zero behavior change, just relocated."""
    try:
        if success:
            _EVENTS_LOGGER.info(
                "channel-send-trace send-returned channel=%s agent=%s alert_event=%s "
                "rec_logger=%s rec_process=%s returned=%r",
                ch.get("channel"), getattr(agent, "slug", None),
                ((rec or {}).get("extra") or {}).get("alert_event"),
                (rec or {}).get("logger"), (rec or {}).get("process"), result,
            )
        else:
            _EVENTS_LOGGER.warning(
                "channel-send-trace FAILED channel=%s agent=%s alert_event=%s "
                "rec_logger=%s rec_process=%s error_type=%s error=%s",
                ch.get("channel"), getattr(agent, "slug", None),
                ((rec or {}).get("extra") or {}).get("alert_event"),
                (rec or {}).get("logger"), (rec or {}).get("process"),
                type(error).__name__, error,
            )
    except Exception:
        pass


async def _send_channel(ch: dict, out: tuple, agent, rec: "dict | None" = None) -> bool:
    spec = CHANNELS.get(ch.get("channel")) if isinstance(ch, dict) else None
    if spec is None or not ch.get("enabled"):
        return False
    capability, send = spec
    if ch.get("gate", True) and not _channel_enabled(capability):
        _log_channel_send_trace_skipped(ch, agent, capability)
        return False
    title, body = out[0], out[1]
    tg = out[2] if len(out) > 2 else None
    # 2026-10-31 — trailing action-agent / alert-agent tag (see the
    # three helpers above). `rec` is None for every pre-existing caller
    # that hasn't been updated to pass it (and every existing test) —
    # a complete no-op in that case, zero behavior change.
    #
    # 2026-11-05, first fix (operator, live screenshot: "the tags should
    # be on the same line") — the tag line used to start its own
    # paragraph (`\n\n{tag_line}`), which read as a disconnected trailing
    # block and, combined with `_safe_truncate_message`'s 200-char
    # diagnostic cap elsewhere, could cut a tag in half with no visual
    # link back to the message it belonged to. Appended directly onto
    # the body's own last line — one space, no newline.
    #
    # 2026-11-05, amended same day (operator, live order-fill alert: "the
    # tags at the bottom are not starting in a new line") — on a
    # multi-line structured body (fill alerts' own
    # Account/side-qty-symbol/Product/"Order id: N" lines), gluing the
    # tag onto that last data line with a bare space read as a run-on
    # continuation of "Order id: N", not a distinct trailing element.
    # Now a single newline — the tag starts its own line, but this is
    # still NOT the old `\n\n` blank-paragraph gap the first fix removed;
    # a lone `\n` keeps the tag visually attached to the message
    # directly above it.
    if rec is not None:
        tag_line = _agent_tag_line(agent, rec)
        body = f"{body}\n{tag_line}"
        if tg:
            tg = f"{tg}\n{tag_line}"
    priority = ch.get("priority")
    # Tier-driven default — ntfy ONLY. `_send_telegram_html`/
    # `_send_telegram_info_html` take no `priority` parameter at all (a
    # bare positional-only signature, no **kwargs) — passing one would
    # raise TypeError and silently break every telegram send for any
    # agent with a tier (i.e. every real agent, since Agent.tier is
    # NOT NULL default "medium"). `_send_email_channel` happens to
    # tolerate it via **_kw, but scoping to ntfy explicitly is the
    # correct fix regardless, matching priority's actual meaning (ntfy
    # notification sound/urgency — meaningless for telegram/email).
    # Explicit per-channel priority still wins; `agent` is the real
    # Agent row configured to render this log-tag type, so `.tier` is
    # always present for this path. Neither set -> omit the kwarg
    # entirely so send_ntfy_alert's own clock-based day/night default
    # applies (unchanged from before this change).
    if not priority and ch.get("channel") == "ntfy":
        from backend.shared.helpers.alert_utils import _TIER_TO_NTFY_PRIORITY
        priority = _TIER_TO_NTFY_PRIORITY.get(getattr(agent, "tier", None))
    kwargs = {"priority": priority} if priority else {}
    if ch.get("channel") == "email":
        # 2026-12-05 email-consistency fix — every renderer's email slot
        # (`out[3]`, when present) is now INNER content only, never a
        # full `<html><body>` document of its own (see
        # `alert_utils._build_email_body()`'s own docstring for why: it
        # is now the ONE shared wrapper, and the pill is a real
        # parameter rendered inside its content div, never spliced into
        # an already-closed document via the former
        # `_append_agent_pill_to_html()`, which this replaces). A
        # renderer that never built a structured (subject, inner_html)
        # pair (`len(out) <= 3` — e.g. `_render_chase_cancel`/
        # `_render_order_correction`) still needs a real email body when
        # routed to this channel — most commonly via
        # `_apply_action_required_email_gate` synthesizing an entry for
        # an agent whose renderer never anticipated email. Falls back
        # to the plain `body` wrapped in `<pre>` so it's readable and a
        # raw `<`/`>` in the text can't corrupt the markup.
        email_payload = out[3] if len(out) > 3 else None
        if email_payload:
            subject, inner_html = email_payload
        else:
            subject, inner_html = (
                f"RamboQuant {title}",
                f"<pre style='white-space:pre-wrap;font-family:monospace'>"
                f"{html.escape(body)}</pre>",
            )
        pill_html = _agent_pill_html(agent, rec) if rec is not None else ""
        from backend.shared.helpers.alert_utils import _build_email_body
        kwargs["email"] = (subject, _build_email_body(inner_html, tag_pill_html=pill_html))
        kwargs["recipients"] = ch.get("recipients")
    if ch.get("channel") == "log":
        kwargs["log_line"] = ch.get("log_line")
        # 2026-11-05 live fix (operator report: a false "unrouted
        # alertable record" self-alert for market_status) — `events.py`'s
        # `_classify_recorded_channel()` pre-bakes `log_agent_slug` onto
        # a channel dict built from an AGENT'S OWN STATIC `events` list,
        # resolved the normal way. A producer that instead supplies its
        # own PER-RECORD dynamic `channels` override (the `out[4]`
        # mechanism BREACH_AGENT/MARKET_STATUS_ALERT_AGENT/etc. use — see
        # `action_send_market_status.py`'s plain
        # `{"channel": "log", "enabled": True}` literal) never goes
        # through that baking step, so `log_agent_slug` was always
        # `None` for those. `_send_log_channel` then stamped
        # `extra["agent_slug"]=None`, and `_looks_alert_shaped()`'s own
        # echo-exclusion (`if extra.get("agent_slug") and not
        # extra.get("alert_event")`) treats `None` as falsy — same as
        # "not present" — so the echo was wrongly NOT excluded and got
        # flagged as a fresh unrouted observation. `agent` here is
        # ALWAYS the real firing Agent row regardless of which path
        # built `ch`, so falling back to its own `.slug` closes the gap
        # for every current and future per-record dynamic-channel
        # producer, not just this one.
        kwargs["agent_slug"] = ch.get("log_agent_slug") or getattr(agent, "slug", None)
        kwargs["sim_mode"] = ch.get("log_sim_mode", False)
    # 2026-11-18 TEMPORARY audit-only diagnostic trace — see
    # `_log_channel_send_trace_outcome`'s own docstring for the full
    # rationale (live audit, ERROR_AGENT catch-all, non-alert-shaped
    # guarantee). Genuinely temporary — remove once the audit question
    # is answered.
    try:
        res = await asyncio.to_thread(send, title, body, tg, **kwargs)
    except Exception as e:
        sys.stderr.write(f"event_agents: {agent.slug} {capability} send failed: {e}\n")
        _log_channel_send_trace_outcome(ch, agent, rec, False, error=e)
        return False
    _log_channel_send_trace_outcome(ch, agent, rec, True, result=res)
    return True


def _dispatch_trace(agent, rec: dict, channel_name: "str | None",
                     resolved: "dict | None", decision: str) -> None:
    """Per-record/per-channel dispatch trace (council item 4) — a single
    DEBUG line stating: matched agent/tag -> resolved channel+priority
    -> whether a code-level gate (the action-required ntfy override, see
    `_apply_action_required_ntfy_gate`) changed or suppressed it -> the
    final decision. This is the one place that makes the hidden second
    gate's effect visible — without it, "what's configured" on an
    agent's own `events` list and "what actually fired" can silently
    diverge with no trace anywhere (the UX review's finding). DEBUG-only
    and routed through this module's own skip-listed logger (see
    `_logger`'s module-level comment) — it is a diagnostic, never itself
    alert-shaped, and costs nothing when DEBUG logging is off."""
    if not _logger.isEnabledFor(10):  # logging.DEBUG, avoided importing `logging` just for this
        return
    extra = rec.get("extra") or {}
    tag = extra.get("alert_event") or (rec.get("tags") or [None])[0]
    _logger.debug(
        "dispatch-trace agent=%s tag=%s channel=%s priority=%s decision=%s",
        getattr(agent, "slug", None), tag, channel_name,
        (resolved or {}).get("priority"), decision,
    )


async def _dispatch_record_channels(
    agent, rec: dict, out: tuple, channels: list, log_only: bool,
    only_channel: "str | None" = None,
) -> int:
    """Send one rendered record to every channel in its (static or
    per-record) channel list. Extracted from `_dispatch_agent` (2026-
    10-23) purely to keep that function's cyclomatic complexity within
    the project's radon gate — no behavior change beyond the binary
    ntfy action-required gate itself.

    `only_channel` (2026-10-25 alert-channel collapse) — set by
    `_dispatch_channel_agent()` for one of the 3 generic channel agents.
    The full per-event channel list (verbatim from the former dedicated
    agent's own per-slug row) is passed in, the forced-email gate runs
    against the FULL list first (so an action-required record still
    gets its email entry appended exactly once, from whichever of the 3
    channel agents evaluates it — see that gate's own docstring), and
    only THEN is the list narrowed to the one channel this agent owns.
    Narrowing before the gate would either lose chase-cancel-alert's
    forced email (filtered out before the gate could append it) or risk
    double-appending if each channel agent's own copy of the list
    already carried a stale email entry. `None` (every other agent) is
    a no-op passthrough — unchanged behavior.

    2026-10 forced-email gate: `_apply_action_required_email_gate` runs
    once against the whole `channels` list (not per-channel like the
    ntfy gate below, since it may need to APPEND a new entry) so an
    action-required record always reaches email even when the
    dispatching agent's own resolved channel list never listed one.
    `log_only` filtering in the loop below still applies to the
    synthesized entry exactly like any other channel.
    """
    rec_priority = _rec_tracked_ntfy_priority(rec)
    action_required = (rec.get("extra") or {}).get("action_required")
    channels = _apply_action_required_email_gate(channels, action_required)
    if only_channel is not None:
        channels = [c for c in channels if isinstance(c, dict) and c.get("channel") == only_channel]
    sent = 0
    for ch in channels:
        channel_name = ch.get("channel") if isinstance(ch, dict) else None
        # A `_log_only` record is one the branch gate or sim-notify
        # gate would normally have suppressed entirely — 'log' is
        # exempt from both (local log write, no external notification
        # cost), every other channel in the SAME record still must not
        # fire. See dispatch_rows docstring for the full rationale.
        if log_only and (not isinstance(ch, dict) or ch.get("channel") != "log"):
            _dispatch_trace(agent, rec, channel_name, None, "suppressed_log_only")
            continue
        eff_ch = _channel_with_tracked_priority(ch, rec_priority)
        # 2026-10-23 chase robustness (fix #4) — binary ntfy gate: skips
        # ntfy entirely for a pure-FYI record, forces urgent for an
        # action-required one, leaves every other channel/record type
        # unchanged. See `_apply_action_required_ntfy_gate`'s own
        # docstring.
        gated_ch = _apply_action_required_ntfy_gate(eff_ch, action_required)
        if gated_ch is None:
            _dispatch_trace(agent, rec, channel_name, eff_ch, "suppressed_action_required_gate")
            continue
        override_applied = gated_ch != eff_ch
        ok = await _send_channel(gated_ch, out, agent, rec)
        decision = "sent" if ok else "send_failed"
        if override_applied:
            decision = f"{decision}_gate_override_applied"
        _dispatch_trace(agent, rec, channel_name, gated_ch, decision)
        if ok:
            sent += 1
    return sent


async def _dispatch_agent(agent, records: list[dict], all_agents: "list | None" = None) -> int:
    # 2026-10-25 alert-channel collapse — one of the 3 generic channel
    # agents (TELEGRAM_CHANNEL_AGENT/NTFY_CHANNEL_AGENT/EMAIL_CHANNEL_AGENT)
    # dispatches through a completely different path: it has no single
    # static renderer, and must never call `alert_routing.resolve_channels()`
    # (its slug has no real per-slug meaning for live dispatch — see
    # `ALERT_EVENT_DISPATCH`'s own docstring). Checked first and returns
    # immediately so neither of those two things below ever runs for it.
    channel_key = _channel_key_for_agent(agent)
    if channel_key is not None:
        return await _dispatch_channel_agent(agent, records, channel_key)
    key = _render_key(agent)
    render = RENDERS.get(key)
    if render is None:
        if key and key not in _unknown_renders:
            _unknown_renders.add(key)
            sys.stderr.write(f"event_agents: {agent.slug} names unknown renderer '{key}'\n")
        return 0
    gated = _gate_spec(agent)
    # 2026-10 routing-tree plan — channels for a static (non-BREACH)
    # agent now come from `alert_routing.resolve_channels()`, not read
    # directly off `agent.events`. Resolved ONCE per agent per dispatch
    # call (not per record): no current rule consults a per-record
    # `level`/`tags` matcher, and BREACH's own dynamic `out[4]` channels
    # (the only real per-record channel source in this codebase) bypass
    # this resolution entirely at the per-record line below, same as
    # before this change.
    agent_channels = alert_routing.resolve_channels(
        name=getattr(agent, "slug", None), priority=getattr(agent, "priority", None),
        agent_events=agent.events,
    )
    # Cheap backstop against the shared repeat-gate consuming its dedup
    # budget for rows that will end up fully suppressed anyway: a GATED
    # agent whose RESOLVED channel list carries no 'log' channel can
    # never rescue a `_log_only` row (see dispatch_rows docstring) — its
    # only possible channels are real notification channels, every one
    # of which will be dropped below regardless. BREACH_AGENT is the one
    # source of a dynamically-added 'log' channel (via out[4]) and is
    # deliberately ungated, so it always reaches render/_gate_passes.
    static_has_log = any(isinstance(e, dict) and e.get("channel") == "log" for e in agent_channels)
    sent = 0
    for rec in records:
        # Structural DEBUG exemption (2026-10-23) — a DEBUG-level record
        # (the `help` action, bare `debug(x)` sugar, or any future
        # DEBUG-tier producer) can NEVER reach a real notification
        # channel, regardless of what any event agent's own `conditions`
        # claim to match. Checked FIRST, before `conditions` is even
        # evaluated, so this applies uniformly to every kind='event'
        # agent — seeded AND any future operator-authored one — never a
        # hardcoded per-agent list. `LogStoreHandler` (log_store.py) is
        # instantiated at `level=logging.INFO`, so a real DEBUG record
        # never reaches this function's `records` list in production
        # today — this is belt-and-suspenders against a future change to
        # that threshold (or a synthetic record built some other way),
        # not the sole protection.
        if rec.get("level") == "DEBUG":
            continue
        # 2026-12 robustness fix (P1) — per-record fault isolation. Before
        # this, an exception anywhere in this block (a bad `conditions`
        # tree, a renderer bug, a channel-send crash) propagated straight
        # out of this loop, aborting not only the REST of this agent's
        # records but — since `dispatch()` has no try/except of its own
        # around this call — every LATER agent's dispatch for the whole
        # batch too, including unrelated action-required alerts. Caught
        # here, logged via `_EVENTS_LOGGER` (NOT this module's own
        # skip-listed `_logger` — see that logger's module-level comment —
        # so the failure is itself visible through the normal log/alert
        # pipeline), and the loop simply continues to the next record.
        try:
            if not evaluate(agent.conditions, Context(log_records=[rec])):
                continue
            if _error_agent_self_alerted(agent, rec, all_agents):
                continue
            log_only = bool(rec.get("_log_only"))
            if log_only and gated and not static_has_log:
                continue
            to_render = _gate_passes(agent, rec, gated)
            if to_render is None:
                continue
            out = render(to_render)
            channels = out[4] if len(out) > 4 else agent_channels
            sent += await _dispatch_record_channels(agent, rec, out, channels, log_only)
        except Exception as e:
            _EVENTS_LOGGER.error(
                f"event_agents: agent {getattr(agent, 'slug', None)!r} failed evaluating/"
                f"rendering a record (alert_event="
                f"{(rec.get('extra') or {}).get('alert_event')!r}): {e}"
            )
            continue
    return sent


_CHANNEL_AGENT_RENDER_SENTINEL = "event_table"


def _channel_key_for_agent(agent) -> "str | None":
    """Non-`None` only for one of the 3 generic channel agents built by
    `_channel_agent_spec()` below. Mirrors `_render_key()`'s own
    action-scan shape, but reads the extra `channel_key` field those 3
    specs' render action carries instead of `render` itself — a channel
    agent's `render` is always the sentinel string, never a real
    renderer name, so `_render_key()`/`RENDERS.get(...)` must never be
    reached for it (see `_dispatch_agent`'s branch, and the sentinel's
    own no-op registration below)."""
    for action in agent.actions or []:
        if (isinstance(action, dict) and action.get("type") == "render"
                and action.get("render") == _CHANNEL_AGENT_RENDER_SENTINEL):
            return action.get("channel_key")
    return None


def _render_event_table_sentinel(rec: dict) -> tuple[str, str]:
    """Never actually invoked. `_dispatch_agent` branches to
    `_dispatch_channel_agent()` for a channel agent BEFORE it ever calls
    `RENDERS.get(_render_key(agent))` — registered here purely so
    `validate_seed_spec()`'s "unknown renderer" check doesn't reject the
    3 channel-agent specs, whose real per-record renderer is picked at
    dispatch time from `ALERT_EVENT_DISPATCH`, not from a static
    `actions[0]['render']` value."""
    return ("", "")


register_renderer(_CHANNEL_AGENT_RENDER_SENTINEL)(_render_event_table_sentinel)


async def _dispatch_channel_agent(agent, records: list[dict], channel_key: str) -> int:
    """Dispatch path for one of the 3 generic channel agents
    (`TELEGRAM_CHANNEL_AGENT`/`NTFY_CHANNEL_AGENT`/`EMAIL_CHANNEL_AGENT`,
    2026-10-25 alert-channel collapse). `agent.conditions` is the single
    OR of every collapsed detector spec's own `(alert_event, min_level,
    where)` leaf (`_CHANNEL_AGENT_CONDITION`) — a record that matches it
    is looked up in `ALERT_EVENT_DISPATCH` by its own `alert_event` to
    find which (now-retired) dedicated agent's renderer and verbatim
    channel list applies, and only the ONE channel entry naming
    `channel_key` from that list is actually sent (via
    `_dispatch_record_channels`'s `only_channel` filter). Firing all 3
    channel agents against the same record therefore reproduces exactly
    the set of real sends that record's former single dedicated agent
    used to make — split across 3 agent objects instead of 1, never
    duplicated and never dropped, since each channel-agent only ever
    claims the one channel it owns.

    Mirrors `_dispatch_agent`'s own per-record loop (DEBUG exemption,
    condition match, `_log_only` suppression) but deliberately omits two
    things that don't apply to any of the 18 collapsed specs: the
    repeat-gate (`_gate_spec`/`_gate_passes` — none of them set
    `actions[0]['gate']`) and `_error_agent_self_alerted` (keyed on
    `ERROR_AGENT`'s own slug, never this agent's)."""
    sent = 0
    for rec in records:
        if rec.get("level") == "DEBUG":
            continue
        # 2026-12 robustness fix (P1) — same per-record fault isolation
        # as `_dispatch_agent`'s own loop (see that loop's comment for
        # the full rationale). Without this, one bad record/renderer here
        # would abort dispatch for the REST of this channel agent's
        # records, and — since `dispatch()` has no per-agent guard either
        # — every other agent in the batch, including the other two
        # channel agents.
        try:
            if not evaluate(agent.conditions, Context(log_records=[rec])):
                continue
            log_only = bool(rec.get("_log_only"))
            if log_only:
                continue
            extra = rec.get("extra") or {}
            entry = ALERT_EVENT_DISPATCH.get(extra.get("alert_event"))
            if entry is None:
                continue
            render = RENDERS.get(entry["render"])
            if render is None:
                continue
            out = render(rec)
            channels = [dict(c) for c in entry["channels"]]
            sent += await _dispatch_record_channels(
                agent, rec, out, channels, log_only, only_channel=channel_key)
        except Exception as e:
            _EVENTS_LOGGER.error(
                f"event_agents: channel agent {getattr(agent, 'slug', None)!r} failed "
                f"evaluating/rendering a record (alert_event="
                f"{(rec.get('extra') or {}).get('alert_event')!r}): {e}"
            )
            continue
    return sent


def _rec_tracked_ntfy_priority(rec: dict) -> "str | None":
    """2026-10-16 fix — a record carrying a real triggering agent's
    `tier` (currently only rich_alert records, via
    _v2_send_rich_alert's logged extras) resolves an ntfy priority
    override for that record, from the REAL tier rather than the
    dispatching agent's own (RICH_ALERT_AGENT is a generic multiplexer,
    always tier="medium"). Extracted from `_dispatch_agent` to keep it
    below the complexity gate.

    2026-10-23 (item 7, `log(...)` priority param) — an EXPLICIT
    `priority` on the record's `extra` (set by a hand-typed
    `log(level=..., priority=..., message=...)` DSL call, see
    `actions.py:emit_log`) wins outright and is checked FIRST: it is a
    more specific, explicit per-call signal than an inferred tier
    default. Only when no explicit `priority` is present does this fall
    back to the existing tier-derived resolution — zero regression for
    every currently-matching event agent. `debug(x)`'s compiled sugar
    never sets `priority`, so it always falls through to the tier
    branch (moot anyway once the DEBUG exemption above drops the
    record before this is ever reached)."""
    extra = rec.get("extra") or {}
    explicit_priority = extra.get("priority")
    if explicit_priority:
        return explicit_priority
    rec_tier = extra.get("tier")
    if not rec_tier:
        return None
    from backend.shared.helpers.alert_utils import _TIER_TO_NTFY_PRIORITY
    return _TIER_TO_NTFY_PRIORITY.get(rec_tier)


def _channel_with_tracked_priority(ch: dict, rec_priority: "str | None") -> dict:
    """Apply `rec_priority` to an ntfy channel entry that sets no
    explicit priority of its own — an operator-configured per-channel
    priority always wins. Extracted from `_dispatch_agent` to keep it
    below the complexity gate."""
    if (rec_priority and isinstance(ch, dict)
            and ch.get("channel") == "ntfy" and not ch.get("priority")):
        return {**ch, "priority": rec_priority}
    return ch


def _apply_action_required_ntfy_gate(ch: dict, action_required: "bool | None") -> "dict | None":
    """2026-10-23 chase robustness (fix #4) — binary ntfy gate, applied
    at DISPATCH time rather than by editing any agent's own stored
    `events` channel list (which would not retroactively change an
    already-seeded `agents` DB row on prod/dev — `load_agents()` reads
    from the DB, not from this module's seed dicts).

    `action_required` is read from the log record's own `extra` dict
    (set `False` by `fill_notify.notify_fills`, `True` by
    `send_order_failure_alert` and the chase cancel-unconfirmed record):
      - `False` (a pure-FYI outcome, e.g. a fill) -> this function
        returns `None` for an ntfy channel, meaning the caller must skip
        sending it entirely, regardless of how the agent's own channel
        list is configured.
      - `True` (operator must take action) -> forces `priority="urgent"`
        on an ntfy channel, overriding any existing per-channel priority
        — a simple binary, not a tier spread.
      - Absent (`None`, the default for every record type not yet
        tagged — ticker/gtt/deploy/etc.) -> `ch` passed through
        unchanged, preserving every existing agent's current behavior.
    Non-ntfy channels are always passed through unchanged.
    """
    if not isinstance(ch, dict) or ch.get("channel") != "ntfy":
        return ch
    if action_required is False:
        return None
    if action_required is True:
        return {**ch, "priority": "urgent"}
    return ch


def _apply_action_required_email_gate(channels: list, action_required: "bool | None") -> list:
    """2026-10 forced-email gate, mirroring
    `_apply_action_required_ntfy_gate` above — "Action-required alerts
    go to both ntfy (already gated) and email" (operator requirement
    #5). Operates on the whole CHANNEL LIST (not one channel dict at a
    time, like the ntfy gate) because it may need to APPEND a new entry
    rather than mutate an existing one.

      - `action_required is True` and no `email` entry already present
        -> appends one (`enabled: True, gate: False` — same
        always-fires convention `order-failure-alert`'s own static
        email entry already uses, since the whole point of this gate is
        an action-required alert must not be silently skipped by a
        capability toggle).
      - `action_required is True` and an `email` entry already exists
        (e.g. `order-failure-alert`'s static per-slug list) -> the list
        is returned unchanged; this gate never duplicates an entry.
      - `False` or `None` (absent, the default for every record type not
        yet tagged) -> the list is returned unchanged, same conservative
        default as the ntfy gate (a pure-FYI or untagged record must
        never GAIN a channel it didn't already have).

    `_send_channel`'s own email branch supplies a default `<pre>`-wrapped
    plain-text body for a renderer (`_render_chase_cancel`,
    `_render_order_correction`) that never built a structured
    `(subject, html_body)` 4th tuple element — see its own comment."""
    if action_required is not True:
        return channels
    if any(isinstance(c, dict) and c.get("channel") == "email" for c in channels):
        return channels
    return [*channels, {"channel": "email", "enabled": True, "gate": False}]


async def dispatch(records: list[dict], agents: list) -> int:
    sent = 0
    for agent in agents:
        # 2026-12 robustness fix (P1) — defence in depth alongside the
        # per-record try/except inside `_dispatch_agent`/
        # `_dispatch_channel_agent`: this backstop catches anything that
        # could still raise OUTSIDE that per-record loop for a given
        # agent (e.g. `alert_routing.resolve_channels()`, `_gate_spec()`,
        # `_channel_key_for_agent()`), so one bad agent can never abort
        # dispatch for every LATER agent in the same batch.
        try:
            sent += await _dispatch_agent(agent, records, agents)
        except Exception as e:
            _EVENTS_LOGGER.error(
                f"event_agents: agent {getattr(agent, 'slug', None)!r} dispatch failed: {e}"
            )
            continue
    return sent


# ─────────────────────────────────────────────────────────────────────
# Catch-all for an unrouted alert-shaped record (council item 5, risk +
# research safety net) — a record that LOOKS like it should alert
# (carries a known alert-tag, at WARNING+) but matches zero active event
# agent's `conditions` used to be silently dropped with no trace at all.
# Now it gets exactly one WARNING self-alert instead — and that
# self-alert must itself reach a real channel (Telegram/ntfy/email), not
# just a log line, or this is the exact same "silent" failure mode the
# risk review wrote this requirement to prevent (2026-10 fix: the first
# version of this code logged the self-alert via `_logger`, this
# module's own `log_store.py`-skip-listed logger — which made it
# impossible for the self-alert to ever reach a real channel at all).

_LEVEL_ORDER = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

# Reserved `alert_event` value for the self-alert's OWN log record. This,
# not logger-name exclusion, is the real recursion guard: the self-alert
# is logged through `_EVENTS_LOGGER` (captured normally by
# `LogStoreHandler`/`dispatch_rows`, so it CAN match a real agent and
# reach a real channel — see `UNROUTED_ALERT_AGENT` below) and carries
# this exact `alert_event`. `_looks_alert_shaped()` explicitly excludes
# any record carrying it, so the self-alert can never be classified as
# "unrouted" itself, regardless of whether `UNROUTED_ALERT_AGENT` is
# active, deleted, or fails to match for some future reason — the guard
# does not depend on the agent match succeeding.
_UNROUTED_ALERT_EVENT = "unrouted_alert"


def _level_at_least(level: "str | None", floor: str) -> bool:
    try:
        return _LEVEL_ORDER.index((level or "INFO").upper()) >= _LEVEL_ORDER.index(floor)
    except ValueError:
        return False


def _known_alert_tags() -> set[str]:
    """DSL-token reuse-first: the vocabulary is `LOG_TAG_TOKENS`
    (`agent_grammar.yaml`'s `log_tags.tags`), the SAME catalog
    `validate_seed_spec()` already checks a seeded agent's own
    `conditions` against — never a second hardcoded list that could
    drift from it."""
    from backend.api.algo.grammar import LOG_TAG_TOKENS
    return {t["token"] for t in LOG_TAG_TOKENS}


def _looks_alert_shaped(rec: dict) -> bool:
    """A record that looks like it should have alerted: WARNING+ level,
    carrying at least one tag from the known alert-tag vocabulary.

    Recursion guard: a record carrying the reserved `alert_event`
    (`_UNROUTED_ALERT_EVENT`) is NEVER alert-shaped by this function's
    own definition — this is what stops the self-alert from ever being
    flagged as itself unrouted, independent of whether it actually
    matched a real agent downstream.

    Second exclusion (2026-10-29 live fix): the 'log' notify-channel's
    own delivery write (`_send_log_channel`,
    grammar_tokens/channel_log.py) stamps `extra["agent_slug"]` but
    deliberately NEVER `extra["alert_event"]` (see that function's own
    docstring — setting one would re-match BREACH_AGENT and loop). That
    record is an ECHO of an agent that already matched its own
    conditions upstream and chose "log" as one of its delivery
    channels — it is not a fresh observation that itself needs to match
    a condition. Without this exclusion it is WARNING+ and tagged
    "agent" (a known alert tag), so every single agent firing that
    includes "log" in its channel list re-triggered this catch-all on
    the very next flush, since no event-agent condition is shaped to
    match a bare tag="agent" record with no `alert_event` — confirmed
    live: this produced a spurious "unrouted alertable record"
    self-alert following literally every regular alert.  The two other
    producers that stamp `agent_slug` (`RICH_ALERT_AGENT`'s
    `rich_alert` / `BREACH_AGENT`'s `breach` in `agent_engine.py` /
    `events.py`) always carry a real `alert_event` alongside it, so
    this check only ever excludes the log-channel echo.

    Third exclusion (2026-11-30 live fix, confirmed via prod
    `log_events`): `orders.py:_chase_snapshot_broker_status_by_id()`'s
    own `asyncio.TimeoutError` branch logs `logger.warning("chases/
    active broker snapshot timed out after 10s")` with no `extra` at
    all. With no owner tags, `log_store.tags_for()`'s fallback stamps
    the bare logger-name tag "orders" (`record.name.rsplit(".",
    1)[-1]`) — which IS in the known alert-tag vocabulary
    (`agent_grammar.yaml:log_tags.tags`) purely by naming coincidence,
    not because this transient 10s fetch-cache timeout on the
    `/orders/chases/active` endpoint is actually alert-worthy. No
    event-agent condition is shaped to match it (unlike the chase-lock-
    eviction case directly above, which now carries its own real
    `alert_event` and is correctly routed, not excluded here), so it
    fell straight through to this catch-all on every occurrence —
    confirmed live: all `unrouted_alert` catch-all fires in prod
    `log_events` since the above chase-lock fix shipped are this exact
    message. This exclusion is deliberately narrow — anchored on BOTH
    the literal producing logger name AND the literal message
    substring — so a genuinely different WARNING/ERROR from
    `orders.py` (a real order-lifecycle alert) is unaffected and still
    reaches the catch-all when nothing else routes it."""
    extra = rec.get("extra") or {}
    if extra.get("alert_event") == _UNROUTED_ALERT_EVENT:
        return False
    if extra.get("agent_slug") and not extra.get("alert_event"):
        return False
    if (rec.get("logger") == "backend.api.routes.orders"
            and "chases/active broker snapshot timed out" in (rec.get("message") or "")):
        return False
    if not _level_at_least(rec.get("level"), "WARNING"):
        return False
    tags = rec.get("tags") or []
    return bool(set(tags) & _known_alert_tags())


def _record_matches_any_agent(rec: dict, agents: list) -> bool:
    """True if at least one agent's own `conditions` match this record —
    independent of channel-level suppression/gating downstream (a
    record that matched an agent but had every channel filtered out by
    `_log_only`/the action-required gate is NOT "unrouted"; it was
    routed, delivery was just suppressed by design — out of scope for
    this catch-all, which is only about condition matching, per the
    plan's own wording)."""
    for agent in agents:
        try:
            if evaluate(agent.conditions, Context(log_records=[rec])):
                return True
        except Exception:
            continue
    return False


def _safe_truncate_message(s: str, limit: int) -> str:
    """Truncate *s* to at most *limit* characters without ever cutting a
    trailing '#tag' fragment in half.

    2026-11-05 live fix (operator-reported, screenshot of the real
    market-status self-alert from before the `_send_channel` `agent_
    slug` fix shipped): the embedded message's hard `[:limit]` cut
    landed mid-way through the trailing `_agent_tag_line()` text,
    rendering as a dangling "...#market_status #" — the second tag's
    leading `#` with nothing after it, confusing on its own even though
    the UNDERLYING tag generation was correct (the full line would have
    read "#market_status #market_status_alert"). If the hard cut lands
    inside the LAST whitespace-delimited word and that word starts with
    '#', the whole dangling fragment is dropped instead of leaving half
    of it visible."""
    if len(s) <= limit:
        return s
    cut = s[:limit]
    last_space = cut.rfind(" ")
    tail = cut[last_space + 1:] if last_space != -1 else cut
    if tail.startswith("#"):
        cut = cut[:last_space] if last_space != -1 else ""
    return cut


def _emit_unrouted_self_alert(rec: dict) -> None:
    """Log the one WARNING self-alert for an unrouted alert-shaped
    record — through `_EVENTS_LOGGER`, NOT `_logger`, so it is captured
    by `LogStoreHandler`/`dispatch_rows()` like any other real alert and
    can actually reach a real channel via `UNROUTED_ALERT_AGENT` below.
    Tagged `["agent"]` (a known, real alert tag) with the reserved
    `alert_event=_UNROUTED_ALERT_EVENT` — `UNROUTED_ALERT_AGENT`'s own
    condition matches exactly that shape. `title`/`body` are pre-built
    onto `extra` for the shared `generic_notice` renderer (the same
    renderer `GTT_ASYMMETRIC_AGENT` etc. already use), mirroring how
    `background.py`'s own `generic_notice` callers build their records.

    Recursion guard: see `_UNROUTED_ALERT_EVENT`'s own comment — this
    record can never be classified as "unrouted" itself by
    `_looks_alert_shaped()`, regardless of whether `UNROUTED_ALERT_AGENT`
    is active or matches."""
    extra = rec.get("extra") or {}
    tags = ",".join(rec.get("tags") or [])
    msg = (
        f"unrouted alertable record: tag={tags} level={rec.get('level')} "
        f"logger={rec.get('logger')} alert_event={extra.get('alert_event')} "
        f"message={_safe_truncate_message(rec.get('message') or '', 200)}"
    )
    _EVENTS_LOGGER.warning(
        msg,
        # 2026-10-25 tag-unification — "alert" added additively alongside
        # the pre-existing "agent" tag so `UNROUTED_ALERT_AGENT`'s own
        # condition (now tag="alert") still matches. See that agent's own
        # dict comment above for why this one, unlike RICH_ALERT_AGENT/
        # BREACH_AGENT, is safe to unify.
        #
        # 2026-11-08 audit fix (item 2) — this self-alert carried NO
        # identity at all, so `resolve_source()`/`_resolve_tag_labels()`
        # used to fall back to a fabricated "manual" (branch 2's old
        # unconditional behavior; see `resolve_source()`'s own docstring
        # for the general fix). It genuinely IS a process event — the
        # catch-all SCAN itself observed an unrouted record, not any
        # human or agent action — so it now carries a real
        # `source_type`/`source_name` pair. Deliberately NOT
        # "Unrouted alert catch-all" (that's `UNROUTED_ALERT_AGENT`'s
        # own `.name`, the agent that DISPATCHES this alert) — using the
        # same string for both the process and the alert-agent label
        # would make `_dedup_source_labels()` collapse the alert-agent's
        # own distinct "via_" tag into the process tag.
        extra={"tags": ["agent", "alert"], "alert_event": _UNROUTED_ALERT_EVENT,
              "title": "Unrouted alertable record", "body": msg,
              "source_type": "process", "source_name": "Alert dispatch scan"},
    )


async def load_agents() -> list:
    now = time.monotonic()
    if now - _cache["at"] < _CACHE_S:
        return _cache["agents"]
    from backend.api.database import async_session
    from backend.api.models import Agent
    try:
        async with async_session() as s:
            rows = (await s.execute(
                select(Agent).where(Agent.kind == "event", Agent.status == "active")
            )).scalars().all()
    except Exception as e:
        # 2026-12 robustness fix (P1) — a transient DB error past the
        # cache's TTL used to propagate straight out of this function,
        # which `dispatch_rows()`'s own top-level try/except turned into
        # dropping the ENTIRE row batch (no dispatch, no unrouted
        # catch-all). Same last-known-good convention already used
        # elsewhere in this codebase for per-account broker data (see
        # CLAUDE.md "Per-account failures degrade one account, never the
        # batch") — serve the stale cached agent list instead.
        # `_cache["at"]` is deliberately left untouched so the NEXT call
        # retries the DB immediately rather than waiting out a fresh
        # `_CACHE_S` window on a list that may now be minutes stale.
        _EVENTS_LOGGER.error(f"event_agents: load_agents DB query failed, serving stale cache: {e}")
        return _cache["agents"]
    _cache.update(at=now, agents=list(rows))
    return _cache["agents"]


def _alerts_enabled_here() -> bool:
    from backend.shared.helpers.utils import config
    return config.get("deploy_branch", "main") == "main"


def _sim_notify_allowed() -> bool:
    from backend.shared.helpers.settings import get_bool
    return get_bool("simulator.notify_during_run", False)


async def dispatch_rows(rows: list[dict]) -> None:
    """Flush one batch of tagged log rows to any matching event agent.

    Two independent gates normally suppress a row entirely: the deploy-
    branch gate (`_alerts_enabled_here`, real notifications only fire from
    the main-branch deploy) and the simulator notify-during-run gate
    (`_sim_notify_allowed`). Both exist to stop telegram/email/ntfy from
    paging a real phone/inbox from a dev instance or a fabricated
    simulator run.

    The 'log' channel is exempt from BOTH gates — it's a local log write
    with no external notification cost, and its whole documented purpose
    ("silent testing of new agents") requires it to keep working on dev
    and during simulator runs. Earlier (pre-fix) this function dropped
    the WHOLE row when a gate failed, which also silenced any 'log'
    channel sharing that row — including a MIXED record (e.g. one agent
    firing both 'telegram' and 'log' with no custom per-channel message,
    which land in the SAME shared record per events.py's message-grouping
    logic). Fix: never drop a row here for branch/sim reasons. Instead,
    stamp it `_log_only` when either gate would have suppressed it, and
    let `_dispatch_agent` filter at the CHANNEL level — 'log' always
    passes, every other channel in that same record still correctly
    stays dark.
    """
    rows = [{**r, "extra": {**(r.get("extra") or {}), **(r.get("_bulk") or {})}} for r in rows]
    rows = [r for r in rows if (r.get("extra") or {}).get("origin") in (None, "main")]
    if not rows:
        return
    branch_ok = _alerts_enabled_here()
    sim_ok = True
    if any((r.get("extra") or {}).get("sim_mode") for r in rows):
        sim_ok = _sim_notify_allowed()
    for r in rows:
        is_sim = bool((r.get("extra") or {}).get("sim_mode"))
        r["_log_only"] = (not branch_ok) or (is_sim and not sim_ok)
    try:
        agents = await load_agents()
        if agents and rows:
            await dispatch(rows, agents)
        _run_unrouted_catch_all(rows, agents)
    except Exception as e:
        sys.stderr.write(f"event_agents: dispatch failed: {e}\n")


def _run_unrouted_catch_all(rows: list[dict], agents: list) -> None:
    """Council item 5 — catch-all for an unrouted alert-shaped record.
    Extracted from `dispatch_rows` purely to keep that function's
    cyclomatic complexity within the project's radon gate (same
    extraction pattern already used for `_dispatch_record_channels`).

    Runs regardless of whether `agents` was non-empty: an empty/failed
    `load_agents()` result means EVERY alert-shaped row in this batch is
    correctly flagged unrouted, which is the right signal for a
    pipeline-wide break (not just one agent's condition being wrong).
    Condition-matching only — independent of the `_log_only`/action-
    required channel-level gates, which are legitimate delivery
    suppression, not "unrouted"."""
    for r in rows:
        if _looks_alert_shaped(r) and not _record_matches_any_agent(r, agents):
            _emit_unrouted_self_alert(r)


ERROR_AGENT = {
    "slug": "error-alert",
    "name": "Error alert",
    "description": "Catch-all for any ERROR (or unrouted CRITICAL) log line "
                    "that isn't already alerted by its own dedicated path.",
    # tag="error" also matches a CRITICAL record as of 2026-10-24 — see
    # `log_store.py:tags_for()`'s own docstring. This condition dict is
    # deliberately left UNCHANGED (no `{"any": [...]}` tag="critical"
    # leaf added here): the fix lives entirely in how `tags_for()` tags
    # a record, so every already-seeded `Agent` row in prod/dev (whose
    # stored `conditions` JSON predates this fix) gets the corrected
    # behavior for free, with no `SEED_VERSION` bump and no DB
    # migration required.
    "conditions": {"log": {"tag": "error", "min_level": "ERROR"}},
    # 2026-10 routing-tree plan — channel selection moved to
    # `alert_routing.py`'s per-slug override table. See `FILL_AGENT`'s
    # comment above for the full rationale; every migrated agent below
    # follows the same pattern without repeating it in full.
    "priority": "medium",
    "actions": [{"type": "render", "render": "error", "gate": True}],
}


def _error_agent_self_alerted(agent, rec: dict, all_agents: "list | None" = None) -> bool:
    """2026-10-23 audit fix (O9) — ERROR_AGENT is a blanket catch-all:
    `log_store.py:tags_for` auto-tags EVERY record with its level name
    lowercased, so ERROR_AGENT's condition (`tag="error", min_level=
    "ERROR"`) matches ANY `logger.error(...)` call anywhere in the
    codebase, regardless of logger name or intent. Several call sites
    (chase's max-attempts exhaustion, `actions_live.py`'s
    `close_position` failure path) already fire their own specific
    operator alert (`send_order_failure_alert`) immediately around the
    same `logger.error` call — without this gate those events
    double-alert: once via their own specific path, once via this
    generic catch-all.

    Callers that already alert mark their `logger.error(...)` call with
    `extra={"self_alerted": True}`. This gate only applies to
    ERROR_AGENT itself (matched by slug) — any other agent that happens
    to condition on `tag="error"`/ERROR level is unaffected, and an
    ERROR record with no `self_alerted` flag dispatches exactly as
    before.

    2026-10-24 — `tags_for()` now also stamps `"error"` on a CRITICAL
    record, so ERROR_AGENT's unchanged catch-all condition also matches
    every bare `logger.critical(...)` call (previously tagged
    `"critical"` only, so it never matched at all and silently never
    alerted). Several CRITICAL call sites already have their OWN
    dedicated, `alert_event`-gated agent (chase's `cancel_unconfirmed`,
    the GTT wing `wing_hard_reject`/`partial_gtt` agents) — every one of
    those tags its record with an `alert_event` extra, which a truly
    bare, unrouted CRITICAL record never carries. So a CRITICAL record
    that carries `alert_event` is treated the same as an explicit
    `self_alerted` flag here: it is presumed already routed to its own
    agent, and is skipped for ERROR_AGENT specifically. A bare CRITICAL
    record with neither flag falls through to ERROR_AGENT exactly like
    a bare ERROR record always has.

    2026-11-08 audit fix (item 7) — the CRITICAL+`alert_event` branch
    above used to assume "already routed", unconditionally, for ANY
    `alert_event` value. That held for every alert_event this file's
    own dedicated agents actually consume (chase's `cancel_unconfirmed`,
    the GTT wing agents) — but a CRITICAL record carrying an
    `alert_event` with NO real dedicated consumer at all (confirmed
    live: `concurrent_chase_refused`, logged by
    `chase.py:_ch_abort_concurrent_refused` with no matching entry in
    `SEEDED_AGENTS`/`ALERT_EVENT_DISPATCH`) was silently DROPPED —
    "looks routed" to both this gate and `_record_matches_any_agent()`'s
    unrouted-catch-all check, but nothing actually delivers it. Fixed:
    this branch now checks whether some OTHER currently-active agent
    genuinely matches the record's own `conditions` — the exact same
    `evaluate()` call `_record_matches_any_agent()` makes — rather than
    assuming a match exists just because the record is CRITICAL-shaped.
    ERROR_AGENT itself and `UNROUTED_ALERT_AGENT` (the condition-match
    catch-all safety net, not a per-event consumer) are excluded from
    this check, so neither can "cover for" the other. The explicit
    `self_alerted=True` opt-out above is untouched — a caller that
    already sent its own notification through a direct call (not an
    event-agent dispatch) keeps that unconditional short-circuit
    regardless of what else is loaded.

    `all_agents=None` (a caller with no full agent list in scope — every
    pre-existing direct test call of this function, and any future bare
    call) preserves the exact pre-fix unconditional-skip behavior for
    this branch: fail toward the established skip when the full live
    agent set isn't available, never toward a surprise double-delivery
    for a test that only constructs a bare ERROR_AGENT.
    """
    if getattr(agent, "slug", None) != ERROR_AGENT["slug"]:
        return False
    extra = rec.get("extra") or {}
    # 2026-11-20 (F3 — live ZG0790 CAPTCHA incident). The producer
    # (`backend/brokers/connections.py:_attempt_login_with_cooloff()`)
    # logs at ERROR level with `"error"` among its tags (so `tags_for()`'s
    # own stamp makes ERROR_AGENT's blanket catch-all structurally
    # match this record too), and sets `extra["self_alerted"] = True`
    # explicitly. The matching precedent is `app_message.py:
    # _route_sinks()` — NOT chase's max-attempts exhaustion or
    # `actions_live.py`'s close-position failure path (both of THOSE
    # pair `self_alerted` with a SEPARATE, direct `send_order_failure_
    # alert()` call outside the dispatch pipeline; the flag there only
    # stops a second, redundant alert on top of one that already went
    # out through a different channel). `app_message.py` has no such
    # second path — a single logged record, consumed only by its own
    # dedicated agent, exactly this producer's shape — so that is the
    # one this follows.
    #
    # Operator-visible consequence of this convention, same as it
    # already is for `app_message.py`: deactivating `BROKER_LOGIN_
    # BLOCKED_AGENT` via the Automation page silences this alert
    # entirely (an unconditional `self_alerted=True` is "trust the
    # caller", not "verify a consumer exists") — a pre-existing,
    # accepted risk class for this whole convention, not a new gap this
    # fix introduces.
    #
    if bool(extra.get("self_alerted")):
        return True
    if rec.get("level") == "CRITICAL" and extra.get("alert_event"):
        if all_agents is None:
            return True
        _excluded_slugs = (ERROR_AGENT["slug"], UNROUTED_ALERT_AGENT["slug"])
        others = [a for a in all_agents if getattr(a, "slug", None) not in _excluded_slugs]
        return _record_matches_any_agent(rec, others)
    return False


CHASE_CANCEL_AGENT = {
    "slug": "chase-cancel-alert",
    "name": "Chase cancel unconfirmed",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`chase.py`) already tags `["chase", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "CRITICAL",
                           "where": {"alert_event": "cancel_unconfirmed"}}},
    # 2026-10 routing-tree plan — channel selection moved to
    # `alert_routing.py`'s per-slug override table (verbatim-identical
    # to the telegram+ntfy(urgent) list this dict used to carry
    # directly; see that table's own comment for the "one of the most
    # severe alert types" rationale this `priority` token reflects).
    "priority": "urgent",
    "actions": [{"type": "render", "render": "chase_cancel"}],
}

PARTIAL_GTT_AGENT = {
    "slug": "partial-gtt-alert",
    "name": "Partial GTT placement",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`orders_place.py`) already tags `["orders", "gtt", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "CRITICAL",
                           "where": {"alert_event": "partial_gtt"}}},
    "priority": "urgent",
    "actions": [{"type": "render", "render": "partial_gtt"}],
}

TEMPLATE_ATTACH_URGENT_AGENT = {
    "slug": "template-attach-urgent",
    "name": "Template attach urgent",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Both producers (`template_attach.py`) already tag
    # `["orders", "gtt", "alert"]`.
    "conditions": {"any": [
        {"log": {"tag": "alert", "min_level": "WARNING", "where": {"alert_event": "wing_unprotected"}}},
        {"log": {"tag": "alert", "min_level": "CRITICAL", "where": {"alert_event": "wing_hard_reject"}}},
    ]},
    "priority": "urgent",
    "actions": [{"type": "render", "render": "template_attach"}],
}

TEMPLATE_ATTACH_HIGH_AGENT = {
    "slug": "template-attach-high",
    "name": "Template attach high",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Both producers (`template_attach.py`) already tag
    # `["orders", "gtt", "alert"]`.
    "conditions": {"any": [
        {"log": {"tag": "alert", "min_level": "WARNING", "where": {"alert_event": "wing_skip"}}},
        {"log": {"tag": "alert", "min_level": "WARNING", "where": {"alert_event": "wing_offset_skip"}}},
    ]},
    "priority": "high",
    "actions": [{"type": "render", "render": "template_attach"}],
}

ORDER_FAILURE_AGENT = {
    "slug": "order-failure-alert",
    "name": "Order failure",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`alert_utils.py`) already tags `["orders", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "order_failure"}}},
    "priority": "urgent",
    "actions": [{"type": "render", "render": "order_failure"}],
}

ORDER_CORRECTION_AGENT = {
    "slug": "order-correction-alert",
    "name": "Order poll correction",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`order_poll.py`) already tags `["orders", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "order_correction"}}},
    "priority": "urgent",
    "actions": [{"type": "render", "render": "order_correction"}],
}

TEMPLATE_GUARD_AGENT = {
    "slug": "template-guard-alert",
    "name": "Template guard",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`template_attach.py`) already tags `["orders", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                           "where": {"alert_event": "template_guard"}}},
    "priority": "high",
    "actions": [{"type": "render", "render": "template_guard"}],
}

TEMPLATE_ATTACH_FAIL_AGENT = {
    "slug": "template-attach-fail-alert",
    "name": "Template attach failed",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`template_attach.py`) already tags `["orders", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "template_attach_fail"}}},
    "priority": "urgent",
    "actions": [{"type": "render", "render": "template_attach_fail"}],
}

MCP_PING_AGENT = {
    "slug": "mcp-ping-alert",
    "name": "MCP audit ping",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`routes/lab.py`) already tags `["mcp", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "INFO", "where": {"alert_event": "mcp_ping"}}},
    "priority": "info",
    "actions": [{"type": "render", "render": "mcp_ping"}],
}

DEPLOY_SYNC_AGENT = {
    "slug": "deploy-sync-alert",
    "name": "Deploy out of sync",
    "description": "Fires when a push lands on dev or main but the webhook "
                    "deploy on the other branch hasn't caught up.",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`background.py`) now also tags `"alert"` (additive,
    # alongside its pre-existing "deploy" tag).
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "deploy_out_of_sync"}}},
    # 2026-10 operator instruction: ntfy removed — a deploy-out-of-sync
    # notice is a developer/ops concern, not something that should page
    # a phone. No replacement channel was requested; the per-slug
    # override in `alert_routing.py` for this slug is an empty list (the
    # agent still fires/renders/logs its condition match — see
    # `_dispatch_agent` — it simply has no channel to send to right
    # now). Add a channel there, not a new mechanism, if one is wanted
    # later.
    "priority": "medium",
    "actions": [{"type": "render", "render": "deploy_sync"}],
}

RICH_ALERT_AGENT = {
    "slug": "agent-alert-rich",
    "name": "Agent alert",
    "description": "Generic multiplexer — renders and delivers every other "
                    "cycle agent's own threshold/breach alert.",
    "conditions": {"log": {"tag": "agent", "min_level": "INFO", "where": {"alert_event": "rich_alert"}}},
    # 2026-10-16 fix (unchanged by the routing-tree migration) — no
    # hardcoded ntfy priority. This agent fans out EVERY other agent's
    # alerts (it's a generic multiplexer, always tier="medium" itself),
    # so a hardcoded "urgent" here forced send_ntfy_alert's 3x-repeat-send
    # behavior onto every single alert regardless of the real triggering
    # agent's own tier — live incident: a routine info-tier scheduled
    # notification (market-open-nse) pushed 3 ntfy alerts. _dispatch_agent
    # resolves the real priority from the record's own carried-through
    # `tier` (see _v2_send_rich_alert's logged extras) — this agent's own
    # `priority` field below is unrelated (routing-table matcher key
    # only, never passed to the ntfy send itself).
    "priority": "medium",
    "actions": [{"type": "render", "render": "rich_alert"}],
}

SUMMARY_AGENT = {
    "slug": "market-summary",
    "name": "Market summary",
    "description": "Sends the scheduled market-open/close funds and "
                    "positions summary.",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`alert_utils.py`) now also tags `"alert"` (additive,
    # alongside its pre-existing "summary" tag).
    "conditions": {"log": {"tag": "alert", "min_level": "INFO", "where": {"alert_event": "summary"}}},
    "priority": "info",
    "actions": [{"type": "render", "render": "summary"}],
}

BREACH_AGENT = {
    "slug": "cycle-breach-alert",
    "name": "Cycle breach",
    "description": "Renders a cycle agent's own threshold-breach detail "
                    "(kind, value, account) when it fires.",
    "conditions": {"log": {"tag": "agent", "min_level": "INFO", "where": {"alert_event": "breach"}}},
    "events": [],
    "actions": [{"type": "render", "render": "breach"}],
}

# ─────────────────────────────────────────────────────────────────────
# Shared table for the `generic_notice` agents (council item 2, 2026-10).
#
# These 5 agents already share the identical renderer (`_render_deploy_sync`,
# registered under the `"generic_notice"` key) and differ only by
# tag/min_level/alert_event and their own channel list — the ONE place a
# "collapse" is actually free (see CLAUDE.md's "Net:" conclusion on the
# 6-agent council review). Per the UX review's explicit instruction, this
# collapses the MECHANISM, not the identity: each row below still builds
# its own separately-named, separately-toggleable `Agent` dict (same
# `slug`/`name` as before, same individual activate/deactivate on the
# Automation page, same per-row last-fired/count) — only the SOURCE of
# each dict's `conditions`/`events` moved from a ~15-line literal to one
# table row + a shared builder. Adding a 6th `generic_notice`-style alert
# in the future is a table row, not a new dict literal.
#
# The resulting `GTT_ASYMMETRIC_AGENT`/`OCO_DOUBLE_FIRE_AGENT`/
# `TICKER_RECOVERED_AGENT`/`TICKER_DEGRADED_AGENT`/`VISITOR_REPORT_AGENT`
# module-level dicts below are byte-identical in `conditions`/`actions`
# content to what this file used to spell out as 5 separate literals —
# confirmed by `test_event_agents.py`'s shared-table-sourcing regression
# test. Channel selection for each (previously this table's own
# `channels` key, fed straight into the built dict's `events`) moved to
# `alert_routing.py`'s per-slug override table in the 2026-10
# routing-tree plan — this table now carries a `priority` token per spec
# instead, matching every other migrated `SEEDED_AGENTS` entry.
_GENERIC_NOTICE_SPECS: tuple[dict, ...] = (
    {"slug": "gtt-asymmetric-alert", "name": "GTT asymmetric",
     "tag": "gtt", "min_level": "WARNING", "alert_event": "gtt_asymmetric",
     "priority": "high"},
    {"slug": "oco-double-fire-alert", "name": "OCO double-fire",
     "tag": "gtt", "min_level": "WARNING", "alert_event": "oco_double_fire",
     "priority": "urgent"},
    {"slug": "ticker-recovered-alert", "name": "Ticker recovered",
     "tag": "broker", "min_level": "INFO", "alert_event": "ticker_recovered",
     "priority": "high"},
    {"slug": "ticker-degraded-alert", "name": "Ticker degraded",
     "tag": "broker", "min_level": "WARNING", "alert_event": "ticker_degraded",
     "priority": "urgent"},
    {"slug": "visitor-report-alert", "name": "Visitor report",
     "tag": "visitor", "min_level": "INFO", "alert_event": "visitor_report",
     "priority": "info", "description": "Sends the periodic site-visitor traffic report."},
    # 2026-11-08 audit fix (item 9) — see `app_message.py:_route_sinks()`'s
    # own docstring for the root cause this closes: a CRITICAL
    # `AppMessage` matched `ERROR_AGENT`'s catch-all condition (enough to
    # look "routed"), but `_error_agent_self_alerted()` then refused to
    # let ERROR_AGENT actually send it — a silent, total drop. `tier`
    # "high" (not "critical") deliberately, since this is a catch-all
    # for ANY `AppMessage` that opts into alerting (error/critical level,
    # or a deploy/alert tag), not exclusively critical-severity events.
    #
    # 2026-11-08 audit fix (item 6, same day) — `min_level` lowered from
    # "WARNING" to "INFO". `app_message.py:_route_sinks()`'s own
    # `should_alert` gate deliberately treats a bare "deploy"/"alert" tag
    # match as alert-worthy at ANY level (pinned by
    # `test_app_message.py::test_route_sinks_logs_tagged_record_on_
    # deploy_tag`, an INFO-level case) — with this agent's `min_level`
    # still at "WARNING", an INFO-level tag-matched `AppMessage` would
    # pass that gate, get logged and tagged "alert", and then match
    # NO agent at all (this one's own condition would reject it, and the
    # unrouted catch-all also requires WARNING+) — silently dropped one
    # step later than the bug this spec originally closed. "INFO" is the
    # correct floor, not lower: the separate, unconditional DEBUG
    # structural exemption in `_dispatch_agent` already drops every
    # DEBUG-level record before any agent's `min_level` is consulted, so
    # there is no lower floor this condition could ever actually see.
    {"slug": "app-message-alert", "name": "App message alert",
     "tag": "alert", "min_level": "INFO", "alert_event": "app_message",
     "priority": "high",
     "description": "Catch-all delivery for any AppMessage (error/critical "
                     "infra event) logged via the unified AppMessage dispatcher."},
)


def _build_generic_notice_agent(spec: dict) -> dict:
    # 2026-10-25 tag-unification — the condition always matches on the
    # additive "alert" tag now, never `spec["tag"]` (the category tag,
    # e.g. "gtt"/"broker"/"visitor") — `where.alert_event` already
    # uniquely discriminates each of these 5 agents, so the category tag
    # was redundant. `spec["tag"]` is kept in the table purely as
    # documentation of which category tag each real producer (in
    # `background.py`) also still carries, additively, alongside "alert".
    # See FILL_AGENT's comment above for the shared rationale.
    return {
        "slug": spec["slug"],
        "name": spec["name"],
        "description": spec.get("description", ""),
        "conditions": {"log": {"tag": "alert", "min_level": spec["min_level"],
                               "where": {"alert_event": spec["alert_event"]}}},
        "priority": spec["priority"],
        "actions": [{"type": "render", "render": "generic_notice"}],
    }


GTT_ASYMMETRIC_AGENT = _build_generic_notice_agent(_GENERIC_NOTICE_SPECS[0])
OCO_DOUBLE_FIRE_AGENT = _build_generic_notice_agent(_GENERIC_NOTICE_SPECS[1])
TICKER_RECOVERED_AGENT = _build_generic_notice_agent(_GENERIC_NOTICE_SPECS[2])
TICKER_DEGRADED_AGENT = _build_generic_notice_agent(_GENERIC_NOTICE_SPECS[3])
VISITOR_REPORT_AGENT = _build_generic_notice_agent(_GENERIC_NOTICE_SPECS[4])
APP_MESSAGE_AGENT = _build_generic_notice_agent(_GENERIC_NOTICE_SPECS[5])

# `generic_notice_identity_extra()` / `_GENERIC_NOTICE_IDENTITY` (2026-11-03
# -> 2026-11-06) — DELETED. That mechanism resolved a fake-agent identity
# (a real `Agent` DB row's id/name) via a per-alert `get_agent_id_by_slug()`
# round-trip purely so `resolve_origin()`'s two-state model ("a real agent,
# or the literal 'manual'") had something to resolve. Every `generic_notice`
# producer in `background.py` now logs a literal `source_type="process"` +
# a real process name instead (operator SSOT instruction: "the source is
# process that generated error... keeping the name as agent is not
# correct") — see `resolve_source()` (alert_utils.py) for the replacement
# mechanism and `_render_deploy_sync()` above for how it's consumed. This
# removes a DB round-trip per alert for every one of these producers.


GTT_NOT_ACCEPTED_AGENT = {
    "slug": "gtt-not-accepted-alert",
    "name": "GTT not accepted",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`template_attach.py`) already tags `["orders", "gtt", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "ERROR",
                           "where": {"alert_event": "gtt_not_accepted"}}},
    "priority": "urgent",
    "actions": [{"type": "render", "render": "gtt_not_accepted"}],
}

FILL_AGENT = {
    "slug": "fill-alert",
    "name": "Fill alert",
    # 2026-10-25 tag-unification: condition tag moved from the category
    # ("orders") to the additive "alert" tag — `where.alert_event` already
    # uniquely discriminates this agent's producer (`fill_notify.py`,
    # tags=["orders", "alert"]), so the category tag was redundant. See
    # `SEED_VERSION`'s own comment for the full rationale shared by every
    # agent touched in this pass.
    "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                           "where": {"alert_event": "filled", "mode": "live"}}},
    # 2026-10-23 chase robustness (fix #4) — a fill is FYI, never
    # action-required; ntfy channel removed from this seed (cosmetic —
    # the REAL enforcement is the binary action_required gate in
    # _dispatch_agent/_apply_action_required_ntfy_gate, which skips ntfy
    # for every fill record regardless of what's already seeded in the
    # `agents` DB table on an existing deployment).
    #
    # 2026-10 routing-tree plan — channel selection moved to
    # `alert_routing.py`'s per-slug override table (verbatim-identical
    # to the `events` list this dict used to carry directly). `priority`
    # is this agent's own severity token, consulted only as a fallback if
    # the per-slug override were ever removed — see `alert_routing.py`'s
    # module docstring for the full precedence order.
    "priority": "medium",
    "actions": [{"type": "render", "render": "fill"}],
}

USER_REGISTERED_AGENT = {
    "slug": "user-registered-alert",
    "name": "User registered",
    # 2026-10 operator-reported gap: `routes/auth.py`'s self-registration
    # endpoint already wrote a real log line for every new user
    # (`logger.info(f"Auth: registered ...")`), but with no
    # `extra={"tags": ..., "alert_event": ...}` at all — unlike every
    # other alert-producing log call in this codebase. It's not that
    # this condition failed to match; there was nothing for ANY event
    # agent to match against. Fixed at the source in `routes/auth.py`
    # (now tags `["auth"]`, `alert_event="user_registered"`, and builds
    # `title`/`body` for the shared `generic_notice` renderer, same
    # contract every other `generic_notice` caller in `background.py`
    # already follows). The pre-existing direct `send_email()` call in
    # `_notify_admins_new_registration()` is unrelated and unchanged —
    # this is an ADDITIVE Telegram+ntfy channel, not a replacement.
    # 2026-10-25 tag-unification (NOT in the original brief's own
    # enumeration — found during fresh verification and included here
    # under the brief's own stated rule "every agent except the 3
    # excluded ones"; flagged explicitly in this pass's own report).
    # `where.alert_event="user_registered"` already uniquely
    # discriminates this agent, so the "auth" category tag is redundant
    # the same way it is for every other migrated agent. Producer
    # (`routes/auth.py:_registration_alert_extra`) now also tags
    # `"alert"` (additive, alongside its pre-existing "auth" tag).
    "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                           "where": {"alert_event": "user_registered"}}},
    # "high", not "urgent" — needs operator attention (approve/reject
    # the new account) but isn't time-critical the way a live-order
    # failure is; matches this codebase's existing priority convention
    # for "needs a look soon, not a 3x-repeat urgent push" alerts (e.g.
    # `TEMPLATE_ATTACH_HIGH_AGENT`/`GTT_ASYMMETRIC_AGENT`).
    "priority": "high",
    "actions": [{"type": "render", "render": "generic_notice"}],
}

UNROUTED_ALERT_AGENT = {
    "slug": "unrouted-alert-catch-all",
    "name": "Unrouted alert catch-all",
    "description": "Last-resort delivery for any alert that matched no "
                    "specific routing rule, so it is never silently dropped.",
    # Matches exactly the shape `_emit_unrouted_self_alert()` builds —
    # tag "alert" (a real, known alert tag; "agent" is still carried
    # additively too), the reserved `alert_event=_UNROUTED_ALERT_EVENT`
    # ("unrouted_alert"). This is the
    # one place the catch-all's self-alert actually reaches a real
    # channel — without an active agent matching this condition, the
    # self-alert would log correctly (captured by LogStoreHandler) but
    # never fire Telegram/ntfy/email, which is the exact silent-failure
    # mode council item 5 exists to prevent.
    # 2026-10-25 tag-unification (NOT in the original brief's own
    # enumeration — found during fresh verification and included here
    # under the brief's own stated rule "every agent except the 3
    # excluded ones"; flagged explicitly in this pass's own report).
    # Unlike RICH_ALERT_AGENT/BREACH_AGENT (also tag="agent", correctly
    # EXCLUDED from this unification), this agent's own producer
    # (`_emit_unrouted_self_alert` below) is a log-tag event-agent
    # producer like every other one in this file — it writes NOTHING to
    # an AgentEvent DB row, so tagging it "alert" cannot double-count a
    # cycle-agent firing the way it would for those two. The reserved
    # `alert_event=_UNROUTED_ALERT_EVENT` guard in `_looks_alert_shaped()`
    # keys on `alert_event`, not on this tag, so the recursion guard is
    # unaffected by this change.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "unrouted_alert"}}},
    # 2026-10 routing-tree plan (Step 4 / Task B) — was a hand-duplicated
    # literal of `alert_routing.CATCH_ALL_CHANNELS`, kept in sync only by
    # a test asserting byte-for-byte equality. Now a DEEP copy (fresh
    # dicts, not just a fresh outer list) built directly from that
    # constant at import time, so the two can never silently drift
    # apart again. Deliberately still NOT a live reference and NOT
    # routed through `alert_routing.resolve_channels()` — this agent's
    # own `events` must keep dispatching unconditionally regardless of
    # `priority`/tier plumbing (it has none), and `CATCH_ALL_CHANNELS`
    # carries `gate: False` on every entry (bypasses capability-enabled
    # checks) specifically because it is the last-resort backstop; a
    # future per-slug/tier rule change to `alert_routing.py` must not be
    # able to accidentally mutate this agent's stored content via a
    # shared list/dict reference.
    "events": [dict(ch) for ch in alert_routing.CATCH_ALL_CHANNELS],
    "actions": [{"type": "render", "render": "generic_notice"}],
}

MARKET_STATUS_ALERT_AGENT = {
    "slug": "market-status-alert",
    "name": "Market status",
    "description": "Renders the daily 05:35 IST NSE/MCX open-or-closed "
                    "status report sent by the send_market_status action.",
    # 2026-11-03 fix (operator: "audit all the alerts and make sure
    # every one of them is generated by alert agent... driven by tags,
    # info levels, and messages in the logs") — new, dedicated agent;
    # `_action_live_send_market_status` used to send Telegram/ntfy
    # directly, bypassing the log+event-agent pipeline entirely. A new
    # slug, not a reuse of the pre-existing "market-status-report"
    # BUILTIN_AGENTS schedule placeholder (agent_engine.py) — that row
    # is `kind` cycle/threshold-shaped (a schedule-only sentinel, see
    # CLAUDE.md's "Kind classification" entry) and exists purely for
    # the /agents page's fire_at_time display + pause toggle; it is
    # never evaluated by `run_cycle()` for this report (see its own
    # comment). Reusing its slug here would be two different seeding
    # mechanisms writing the same Agent row under two different `kind`
    # values — this agent is a completely separate row.
    "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                           "where": {"alert_event": "market_status"}}},
    "priority": "info",
    # 2026-11-05 simplification (operator: "move market status onto the
    # static events config now that it no longer needs content-
    # conditional routing") — `events` used to be deliberately omitted
    # here, with the real channel list carried per-record via
    # `_render_market_status`'s `out[4]` (the SAME mechanism BREACH_AGENT
    # needs, because a breach's channel set genuinely varies per firing
    # by severity/account). Market status never had that kind of
    # per-firing variability — its only reason for the dynamic path was
    # a telegram-always/ntfy-if-open decision that the 2026-11-04
    # channel-routing audit already removed (`_action_live_send_market_
    # status` now sends the SAME fixed set — log, telegram, email — every
    # day, open or closed). Moving it back to a plain static `events`
    # list closes the exact gap that caused the false "unrouted
    # alertable record" self-alert (see `_send_channel`'s own fix above):
    # the per-record dynamic path never baked `log_agent_slug` the way
    # the static path's `_dispatch_agent()` resolution does.
    #
    # 2026-12-03 (operator: "market open and close alerts should not
    # reach email") — lost its `email` entry (SEED_VERSION 14 -> 15, so
    # this reaches an already-seeded, operator-unmodified prod/dev row —
    # see `SEED_VERSION`'s own comment and `seed_action()`'s docstring).
    "events": [
        {"channel": "log",      "enabled": True},
        {"channel": "telegram", "enabled": True},
    ],
    "actions": [{"type": "render", "render": "market_status"}],
}

# RETIRED 2026-11 (channel-authoring retirement — the `notify=[...]`
# action param it rendered has no replacement, see `actions.py`'s
# former "Part B" block and `routes/agents.py:_age_validate_action_
# entries`'s rejection of a `notify` key). Kept defined, NOT deleted —
# `_RETIRED_SLUGS` below still needs its slug to deactivate any
# already-seeded row on next startup (same deactivate-never-delete
# convention as the 2026-10-25 alert-channel collapse). Deliberately
# NOT added to `_COLLAPSED_DETECTOR_SPECS` — that tuple feeds
# `_build_alert_event_dispatch_table()`, which would wire
# `action_notify` into the 3 generic channel agents via a per-slug
# override this slug no longer has; its mechanism is retired outright,
# not folded into the channel-agent collapse. Removed from
# `SEEDED_AGENTS` below, so `seed_event_agents()`'s insert/update loop
# never touches it again.
ACTION_NOTIFY_AGENT = {
    "slug": "action-notify-alert",
    "name": "Agent action notify",
    "description": "RETIRED — used to render a DO-clause action's own "
                    "declared notify=[...] channels. That action param "
                    "has been removed with no replacement.",
    "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                           "where": {"alert_event": "action_notify"}}},
    "priority": "info",
    # Inert post-retirement — never seeded, never dispatched (this dict
    # is kept only so `_RETIRED_SLUGS`/`_NOTIFY_ACTION_RETIRED_SLUGS` can
    # reference its own `slug` instead of a bare string literal). The
    # renderer it used to name, `"action_notify"`, is unregistered
    # (`_render_action_notify` is deleted); `[]` here makes that
    # explicit rather than pointing at a dangling renderer name a future
    # reader might assume still exists.
    "actions": [],
}

ORDER_CANCELLED_AGENT = {
    "slug": "order-cancelled-alert",
    "name": "Order cancelled",
    "description": "Renders a postback CANCELLED alert that isn't "
                    "chase's own routine cancel-and-replace re-quote.",
    # 2026-11-03 fix (Wave 3, final wave, of the alert-agent audit —
    # operator: "audit all the alerts and make sure every one of them
    # is generated by alert agent... driven by tags") — new, dedicated
    # agent; `orders.py:_opp_send_cancel_alert` used to call
    # send_ntfy_alert directly, bypassing the log+event-agent pipeline.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "order_cancelled"}}},
    "priority": "high",
    # `events` deliberately omitted — this agent's channel list comes
    # from `alert_routing._PER_SLUG_OVERRIDES["order-cancelled-alert"]`
    # (2026-11 channel-authoring retirement — this used to be a
    # per-record `extra['action_required']` binary gate ONLY, with the
    # base channel list carried via a dynamic `out[4]` override in
    # `_render_order_cancelled`; that renderer is now a plain
    # passthrough and the base list lives in `alert_routing.py` like
    # every other migrated agent's). The `action_required` binary gate
    # (always True here — the chase-requote case never reaches this
    # agent at all, filtered out at the producer before any log record
    # is written) still applies generically on top, via
    # `_dispatch_record_channels`.
    "actions": [{"type": "render", "render": "order_cancelled"}],
}

AGENT_CLOSE_HOLD_ALERT_AGENT = {
    "slug": "agent-close-hold-alert",
    "name": "Agent close held",
    "description": "Renders a newly-staged AGENT_CLOSE hold — a "
                    "require_release agent's close_position staged for "
                    "operator review instead of placed live.",
    # 2026-11 channel-authoring retirement — new, dedicated agent;
    # `actions_live.py:_al_send_agent_close_hold_alert` used to embed
    # its own hardcoded `[telegram, ntfy]` channel list in `extra`,
    # dispatched through the (now-retired) generic `ACTION_NOTIFY_AGENT`
    # above via its `_render_action_notify`. `events` deliberately
    # omitted — this agent's channel list comes from
    # `alert_routing._PER_SLUG_OVERRIDES["agent-close-hold-alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "agent_close_hold"}}},
    "priority": "high",
    "actions": [{"type": "render", "render": "agent_close_hold"}],
}

GTT_ORPHAN_CANCELLED_AGENT = {
    "slug": "gtt-orphan-cancelled-alert",
    "name": "GTT orphan cancelled",
    "description": "Notifies that an outstanding TP/SL GTT was "
                    "auto-cancelled because its position was already "
                    "closed through another order.",
    # Notifies on an auto-cancelled orphan GTT; telegram-only by design
    # ("nothing to act on for ntfy").
    #
    # 2026-11-19 — folded into `_COLLAPSED_DETECTOR_SPECS` below (no
    # longer a standalone seeded row in `SEEDED_AGENTS`). Its real
    # channel (telegram-only — "nothing to act on for ntfy") is unchanged,
    # still carried via `alert_routing._PER_SLUG_OVERRIDES["gtt-orphan-
    # cancelled-alert"]`, which `_build_alert_event_dispatch_table()`
    # reads the same way it reads every other collapsed spec's override.
    "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                           "where": {"alert_event": "gtt_orphan_cancelled"}}},
    "priority": "info",
    "actions": [{"type": "render", "render": "generic_notice"}],
}

DRAFT_SWEEP_AGENT = {
    "slug": "draft-sweep-alert",
    "name": "Draft sweep",
    "description": "Notifies how many stale draft orders were cleared "
                    "by the 08:00 IST market-open sweep.",
    # 2026-11 alert-agent audit fix — `background.py:_ds_tick_draft_
    # sweep()` used to call `alert_utils._send_telegram_info()`
    # directly, bypassing this file's log-then-dispatch pipeline
    # entirely (no agent, no routing). Standalone dedicated agent — its
    # real channel is `telegram_info` only (matching the old direct
    # call's own channel), which the 3 generic channel agents' own
    # `only_channel` filter (exact match against "telegram"/"ntfy"/
    # "email") cannot route to. NOT folded into `_COLLAPSED_DETECTOR_
    # SPECS` for that structural reason — same as `visitor-report-alert`/
    # `deploy-sync-alert`/`market-summary` staying dedicated (2026-11-19
    # fold's own block comment, above `_COLLAPSED_DETECTOR_SPECS`).
    "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                           "where": {"alert_event": "draft_sweep"}}},
    "priority": "info",
    "actions": [{"type": "render", "render": "generic_notice"}],
}

BROKER_LOGIN_BLOCKED_AGENT = {
    "slug": "broker-login-blocked-alert",
    "name": "Broker login blocked",
    "description": "A broker account's login cooloff escalated to its "
                    "worst tier — reached max cooloff without a "
                    "successful login. Fires once per account per "
                    "escalation episode, not per retry.",
    # Producer: `backend/brokers/connections.py:
    # _attempt_login_with_cooloff()`, which sets `self_alerted=True` —
    # see `_error_agent_self_alerted()`'s own docstring for why that
    # prevents a double-fire through `ERROR_AGENT`'s catch-all, and
    # `_render_broker_login_blocked`'s own docstring for why this uses a
    # dedicated renderer rather than `generic_notice`. Deactivating this
    # agent silences the alert entirely — same accepted tradeoff
    # `app_message.py` already has.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "broker_login_blocked"}}},
    "priority": "critical",
    # `events` deliberately omitted — channel list comes from
    # `alert_routing._PER_SLUG_OVERRIDES["broker-login-blocked-alert"]`
    # (telegram + ntfy + email, all `gate: False` — same convention as
    # `order-failure-alert`: this fires rarely, once per account per
    # worst-tier cooloff escalation, and is serious by construction, so
    # it must reach every channel regardless of capability-enabled
    # toggles). `action_required=True` on the producer's log record ALSO
    # forces the binary ntfy/email gates (`_apply_action_required_ntfy_
    # gate`/`_apply_action_required_email_gate`) as belt-and-suspenders
    # on top of the explicit channel list above — harmless overlap, not
    # a conflict: both paths converge on the same three channels.
    "actions": [{"type": "render", "render": "broker_login_blocked"}],
}

PNL_RECONCILIATION_AGENT = {
    "slug": "pnl-reconciliation-alert",
    "name": "P&L reconciliation disagreement",
    "description": "A Kite Console P&L backfill/sync run found at least "
                    "one (account, symbol root, expiry) group where the "
                    "broker-authoritative CSV figure disagrees with "
                    "daily_book's own realized P&L beyond tolerance. A "
                    "data-quality finding, not a trading-risk alert.",
    # Producer: `scripts/kite_console_pnl_sync.py:
    # alert_pnl_reconciliation_disagreement()`, logged through that
    # script's own module logger (standalone, short-lived process — see
    # that function's own docstring for why that's safe) at WARNING,
    # never ERROR+ — a WARNING is never auto-tagged "error" by
    # `tags_for()`, so it can never double-fire through ERROR_AGENT's
    # `min_level="ERROR"` catch-all. Fires AT MOST once per
    # backfill/sync run (one summary record covering every disagreeing
    # group that run found), only when at least one group's status is
    # "disagree" — a "missing"/"match" group is never alert-worthy on
    # its own and never reaches this condition. Standalone dedicated
    # agent (same shape as DRAFT_SWEEP_AGENT/BROKER_LOGIN_BLOCKED_AGENT)
    # rather than folded into the 3 generic channel agents — its real
    # channel is `telegram_info` only (an FYI data-quality finding, not
    # action-required), which the generic channel agents' `only_channel`
    # exact-match filter cannot route to.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "pnl_reconciliation_disagreement"}}},
    "priority": "medium",
    # `events` deliberately omitted — channel list comes from
    # `alert_routing._PER_SLUG_OVERRIDES["pnl-reconciliation-alert"]`
    # (telegram_info only — FYI, not action-required).
    "actions": [{"type": "render", "render": "generic_notice"}],
}

CHASE_LOCK_EVICTED_AGENT = {
    "slug": "chase-lock-evicted-alert",
    "name": "Chase lock evicted",
    "description": "chase_order()'s own per-(account, exchange, symbol) "
                    "position lock expired its 1800s TTL and was lazily "
                    "evicted on the next mint — routine internal "
                    "housekeeping, fully self-resolving. No operator "
                    "action is implied; log-only.",
    # 2026-11-28 live incident — all 22 `unrouted_alert` catch-all fires
    # in the prior 14 days of prod `agent_events`/`log_events` were this
    # IDENTICAL message (`chase.py:_get_chase_position_lock`), paging
    # Telegram+ntfy on every eviction because the producer carried no
    # `alert_event` at all. Producer now tags `["chase", "alert"]` (see
    # `chase.py`'s own comment on that log call) and sets
    # `alert_event="chase_lock_evicted"` — this spec gives
    # `_record_matches_any_agent()` something real to match, which is
    # what stops the record from reaching `_emit_unrouted_self_alert()`
    # in the first place (routing alone, with no matching condition
    # anywhere, would NOT have been enough — see
    # `event_agents.py`'s own module docstring / `_run_unrouted_catch_
    # all()`). NOT a standalone `SEEDED_AGENTS` entry: folded straight
    # into `_COLLAPSED_DETECTOR_SPECS` below, because its real channel
    # list is a plain empty `[]` (see `alert_routing._PER_SLUG_
    # OVERRIDES["chase-lock-evicted-alert"]`'s own comment) — unlike
    # `draft-sweep-alert`/`broker-login-blocked-alert`/`pnl-
    # reconciliation-alert` just above (each pinned to `telegram_info`,
    # a channel the 3 generic channel agents' `only_channel` exact-
    # match filter cannot route to), an EMPTY channel list is exactly
    # what that filter already produces correctly for any channel key,
    # so there is no structural reason this needs its own dedicated
    # agent.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "chase_lock_evicted"}}},
    "priority": "low",
    "actions": [{"type": "render", "render": "generic_notice"}],
}


SEED_VERSION = 15
# 2026-12-03 (14 -> 15): `MARKET_STATUS_ALERT_AGENT` lost its `email`
# entry (operator: "market open and close alerts should not reach
# email") — see that agent's own `events` comment.
#
# Bump this whenever an EXISTING seeded row's `conditions`/`events`/
# `actions` shape changes (so already-seeded prod/dev rows get
# re-synced) — a brand-new slug doesn't strictly need a bump, since
# `seed_action()` returns 'insert' unconditionally for a missing row,
# but every addition here bumps it anyway for auditable history. See
# `seed_action()`'s own docstring for the hash-based `modified_skip`
# protection that keeps an operator-edited row from being silently
# overwritten on a bump. Per-version detail lives in git log, not here.
#
# 2026-11-28 (13 -> 14): `CHASE_LOCK_EVICTED_AGENT` folds into
# `_COLLAPSED_DETECTOR_SPECS` below. This is NOT a brand-new standalone
# `SEEDED_AGENTS` row (so, strictly, no bump would have been required
# for ITS OWN insert) — the bump is needed because folding adds a new
# leaf to `_CHANNEL_AGENT_CONDITION`, the single `conditions` dict
# shared by the 3 ALREADY-SEEDED `alert-channel-telegram`/`-ntfy`/
# `-email` DB rows. Without the bump, those 3 rows' stored `conditions`
# on prod/dev stay at the pre-fix shape forever, `_record_matches_any_
# agent()` (which reads DB-loaded agents, not this module's live specs)
# never matches a `chase_lock_evicted` record, and the fix is a no-op
# in production. Pre-flight: `scripts/alert_seed_audit.py` confirmed
# all 3 rows hash-clean (no `modified_skip` risk) on both prod and dev
# before this bump shipped.


def validate_seed_spec(spec: dict) -> list[str]:
    """Errors that would make a seeded agent silently never fire or never render."""
    from backend.api.algo.grammar import LOG_TAG_TOKENS
    known_tags = {t["token"] for t in LOG_TAG_TOKENS}
    errors: list[str] = []
    if not spec.get("slug"):
        errors.append("missing slug")
    if spec.get("kind", "event") != "event":
        errors.append("seeded agents must be kind 'event'")
    for leaf in _log_leaves(spec.get("conditions") or {}):
        tag = (leaf.get("tag") or "")
        if tag not in known_tags:
            errors.append(f"unknown log tag '{tag}'")
        if str(leaf.get("min_level", "INFO")).upper() not in _LEVEL_NAMES:
            errors.append(f"unknown min_level '{leaf.get('min_level')}'")
    for action in spec.get("actions") or []:
        if isinstance(action, dict) and action.get("type") == "render" and action.get("render") not in RENDERS:
            errors.append(f"unknown renderer '{action.get('render')}'")
    for ch in spec.get("events") or []:
        if not isinstance(ch, dict) or ch.get("channel") not in CHANNELS:
            errors.append(f"unknown channel {ch!r}")
    # 2026-10 routing-tree plan — a seeded agent's `priority` (the
    # routing-table matcher key, see `alert_routing.py`'s module
    # docstring) must be a recognised tier, or it would silently never
    # match `_TIER_DEFAULTS` and fall straight through to the catch-all.
    # `None`/absent is fine — every one of the 20 migrated agents also
    # has a per-slug override that's consulted first.
    priority = spec.get("priority")
    if priority is not None and priority not in alert_routing.KNOWN_PRIORITIES:
        errors.append(f"unknown priority '{priority}'")
    return errors


_LEVEL_NAMES = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


def _log_leaves(cond) -> list[dict]:
    if not isinstance(cond, dict):
        return []
    if "log" in cond and isinstance(cond["log"], dict):
        return [cond["log"]]
    out: list[dict] = []
    for key in ("all", "any"):
        for child in cond.get(key) or []:
            out.extend(_log_leaves(child))
    if "not" in cond:
        out.extend(_log_leaves(cond["not"]))
    return out


# ─────────────────────────────────────────────────────────────────────
# 2026-10-25 alert-channel collapse (council revisit of the 2026-10
# "collapse rejected" decision, see docs/specs/ALERT_AGENTS_DESIGN.md
# §3.9/§3.22) — 16 of the 23 detector specs above (CHASE_CANCEL_AGENT,
# PARTIAL_GTT_AGENT, TEMPLATE_ATTACH_URGENT_AGENT,
# TEMPLATE_ATTACH_HIGH_AGENT, ORDER_FAILURE_AGENT, ORDER_CORRECTION_AGENT,
# TEMPLATE_GUARD_AGENT, TEMPLATE_ATTACH_FAIL_AGENT, MCP_PING_AGENT,
# GTT_ASYMMETRIC_AGENT, OCO_DOUBLE_FIRE_AGENT, TICKER_RECOVERED_AGENT,
# TICKER_DEGRADED_AGENT, GTT_NOT_ACCEPTED_AGENT, FILL_AGENT,
# USER_REGISTERED_AGENT) no longer get their own standalone seeded Agent
# row — their dicts are KEPT, byte-identical, as plain detector data
# (still read by `test_event_agent_tag_unification.py`'s existing
# per-agent condition pins, and by `_build_alert_event_dispatch_table()`
# below), but are removed from `SEEDED_AGENTS` and retired on the next
# reseed (`_RETIRED_SLUGS`, below `SEEDED_AGENTS`).
#
# 7 specs are deliberately NOT collapsed, each for a structural reason
# that does not apply to the 16 above:
#   - ERROR_AGENT: a blanket catch-all keyed on `tag="error"` with NO
#     `alert_event` at all (matches ANY ERROR+/CRITICAL log codebase-
#     wide), carries the repeat-gate (`actions[0]['gate']=True`), and
#     `_error_agent_self_alerted` keys on its literal slug. None of
#     this fits a per-`alert_event` dispatch table.
#   - VISITOR_REPORT_AGENT: its real channel is `telegram_info` only
#     (see `alert_routing._PER_SLUG_OVERRIDES["visitor-report-alert"]`)
#     — a dedicated channel none of the 3 generic channel agents below
#     cover, same reason DEPLOY_SYNC_AGENT/SUMMARY_AGENT stay dedicated.
#   - DEPLOY_SYNC_AGENT / SUMMARY_AGENT: dedicated channels
#     (`telegram_deploy` / `telegram_info` + email), not generic
#     telegram/ntfy/email.
#   - RICH_ALERT_AGENT / BREACH_AGENT: fire from the cycle-agent engine
#     pipeline (not a log-tag producer event), already write a real
#     `AgentEvent` row, and (RICH_ALERT_AGENT) resolve ntfy priority
#     from a per-record tracked tier rather than a static table entry.
#   - UNROUTED_ALERT_AGENT: the condition-match catch-all safety net
#     itself — must keep dispatching unconditionally regardless of the
#     routing tree, exactly as before.
#
# The result: 3 new generic channel agents (`TELEGRAM_CHANNEL_AGENT`/
# `NTFY_CHANNEL_AGENT`/`EMAIL_CHANNEL_AGENT`) + the 7 kept-dedicated
# specs = 10 real seeded agents, down from 23. Per-event toggle on the
# Automation page is lost for the 16 collapsed events — they share one
# activate/deactivate switch per channel now, not one each. This is a
# known, accepted tradeoff (there is no live reader of `trigger_count`/
# `last_triggered_at` for ANY `kind='event'` agent today — only
# `agent_engine.py`'s cycle-agent path writes those columns — so no
# per-type fire-count observability is lost on top of the toggle).
# `extra['alert_event']` on the dispatched/logged record is UNCHANGED
# and still carries the specific type, so the Alerts tab / log history
# still supports per-type filtering even though the Automation page's
# per-agent row count collapses to per-channel.
# ─────────────────────────────────────────────────────────────────────

_COLLAPSED_DETECTOR_SPECS: tuple[dict, ...] = (
    CHASE_CANCEL_AGENT, PARTIAL_GTT_AGENT, TEMPLATE_ATTACH_URGENT_AGENT,
    TEMPLATE_ATTACH_HIGH_AGENT, ORDER_FAILURE_AGENT, ORDER_CORRECTION_AGENT,
    TEMPLATE_GUARD_AGENT, TEMPLATE_ATTACH_FAIL_AGENT, MCP_PING_AGENT,
    GTT_ASYMMETRIC_AGENT, OCO_DOUBLE_FIRE_AGENT, TICKER_RECOVERED_AGENT,
    TICKER_DEGRADED_AGENT, GTT_NOT_ACCEPTED_AGENT, FILL_AGENT, USER_REGISTERED_AGENT,
    # 2026-11-19 (SEED_VERSION 10 -> 11) — two more stragglers folded in,
    # byte-identical `conditions`/`actions`/`slug`/`name`, same shape as
    # every other entry above. `GTT_ORPHAN_CANCELLED_AGENT` already had
    # its own `alert_routing._PER_SLUG_OVERRIDES` row (telegram-only, left
    # unchanged). `APP_MESSAGE_AGENT` had NO override row before this —
    # it resolved via `_TIER_DEFAULTS["high"]` — so a new per-slug row was
    # added to `alert_routing.py` FIRST, freezing that exact resolution
    # (telegram + ntfy[priority=high]), so folding it here cannot silently
    # drop to `[]` (the table's own default for a missing override) and
    # reopen the 2026-11-08 CRITICAL-AppMessage silent-drop bug this agent
    # exists to fix. `draft-sweep-alert` is NOT folded — its sole channel
    # is `telegram_info`, which the 3 generic channel agents' `only_channel`
    # filter (exact match against "telegram"/"ntfy"/"email") cannot route
    # to, the same reason `visitor-report-alert`/`deploy-sync-alert`/
    # `market-summary` stay dedicated (see the block comment above this
    # tuple).
    GTT_ORPHAN_CANCELLED_AGENT, APP_MESSAGE_AGENT,
    # 2026-11-28 (SEED_VERSION 13 -> 14) — `CHASE_LOCK_EVICTED_AGENT`,
    # the first entry here that was NEVER a standalone `SEEDED_AGENTS`
    # row before folding (every entry above WAS standalone, then
    # retired into this table). Nothing about the mechanism requires
    # prior standalone existence — `_build_alert_event_dispatch_table()`
    # only needs `slug`/`conditions`/`actions`, and `_retire_collapsed_
    # event_agents()` deactivating a slug with no matching DB row is a
    # harmless no-op. See `CHASE_LOCK_EVICTED_AGENT`'s own comment above
    # for the incident this closes.
    CHASE_LOCK_EVICTED_AGENT,
)


def _alert_event_leaves(spec: dict) -> list[dict]:
    """Every `{alert_event, min_level, where}` leaf a collapsed detector
    spec's own `conditions` matches on — one leaf for a bare
    `{"log": {...}}` condition, one PER BRANCH for the two 2-event specs
    (`TEMPLATE_ATTACH_URGENT_AGENT`: wing_unprotected/wing_hard_reject;
    `TEMPLATE_ATTACH_HIGH_AGENT`: wing_skip/wing_offset_skip) — each
    branch keeps its OWN `min_level`, exactly reproducing what matching
    against that spec's `conditions` directly would have required."""
    out: list[dict] = []
    for leaf in _log_leaves(spec["conditions"]):
        where = leaf.get("where") or {}
        alert_event = where.get("alert_event")
        if alert_event is None:
            continue
        out.append({"alert_event": alert_event, "min_level": leaf.get("min_level", "INFO"), "where": where})
    return out


def _build_alert_event_dispatch_table() -> dict[str, dict]:
    """`alert_event` -> `{min_level, where, render, channels}`.

    Every field is READ, never retyped, from the collapsed spec's own
    `conditions`/`actions` and from `alert_routing._PER_SLUG_OVERRIDES
    [spec['slug']]` — the exact verbatim channel list that spec's own
    (now-retired) standalone Agent row used to resolve to. This is the
    one place §3.9's "conditions/channels would be duplicated" objection
    is actually answered: there is nothing here to retype, because
    nothing here is typed at all — it's derived.

    `TEMPLATE_ATTACH_URGENT_AGENT`/`TEMPLATE_ATTACH_HIGH_AGENT` each
    contribute 2 table entries (one per `alert_event`), sharing that
    one spec's single channel list — exactly matching the brief's own
    "two entries per pair, same channel/render data" instruction.
    """
    table: dict[str, dict] = {}
    for spec in _COLLAPSED_DETECTOR_SPECS:
        render = _render_key(SimpleNamespace(actions=spec["actions"]))
        channels = alert_routing._PER_SLUG_OVERRIDES.get(spec["slug"], [])
        for leaf in _alert_event_leaves(spec):
            table[leaf["alert_event"]] = {
                "min_level": leaf["min_level"], "where": leaf["where"],
                "render": render, "channels": channels, "source_slug": spec["slug"],
            }
    return table


# Public — read by `_dispatch_channel_agent()` above and by
# `test_alert_event_channel_collapse.py`. 20 entries (18 specs, 2 of
# which contribute 2 `alert_event` keys each).
ALERT_EVENT_DISPATCH: dict[str, dict] = _build_alert_event_dispatch_table()


def _build_shared_channel_condition() -> dict:
    """The single `{"any": [...]}` condition all 3 generic channel
    agents share — one `{"log": {"tag": "alert", "min_level": ...,
    "where": ...}}` leaf per `ALERT_EVENT_DISPATCH` entry, reproducing
    EXACTLY the per-event min_level/where match semantics each
    collapsed spec's own condition enforced on its own. This is what
    keeps an unknown/future `alert_event`, or a known one logged BELOW
    its required `min_level`, from matching — both fall through to
    `UNROUTED_ALERT_AGENT`'s catch-all exactly as they did before this
    collapse, instead of the bare `{"tag":"alert","min_level":"INFO"}`
    shape (rejected on review — see this plan's own report) which would
    have (a) matched every alert-tagged record regardless of
    `alert_event`, defeating the catch-all's unknown-event test, and
    (b) dropped `FILL_AGENT`'s `mode: "live"` filter, leaking paper/sim
    fills to Telegram."""
    leaves = [
        {"log": {"tag": "alert", "min_level": entry["min_level"], "where": entry["where"]}}
        for entry in ALERT_EVENT_DISPATCH.values()
    ]
    # A FLAT N-ary {"any": [a, b, c, ...]} list is NOT what the frontend's
    # `a | b | c` parser produces. `parseOrExpr` (agents.js) is a plain
    # LEFT-TO-RIGHT FOLD: node = a; then node = {left: node, right: b} per
    # iteration — left-ASSOCIATIVE, so "a | b | c | d" nests as
    # {"any": [{"any": [{"any": [a, b]}, c]}, d]}, the FIRST leaf deepest,
    # not outermost. (AGENTS_GRAMMAR_EBNF.md's own "Event agents" comment
    # describing a right-nested shape is itself imprecise — the real
    # parser code is authoritative; verified directly against it.)
    # Opening one of these 3 agents in Console and saving with zero real
    # changes decompiles-then-recompiles through that exact parser, so
    # matching its fold here means compute_seed_spec_hash() never
    # misclassifies an untouched row as operator-modified on the next
    # SEED_VERSION bump.
    node = leaves[0]
    for leaf in leaves[1:]:
        node = {"any": [node, leaf]}
    return node


_CHANNEL_AGENT_CONDITION: dict = _build_shared_channel_condition()


def _channel_agent_spec(slug: str, name: str, channel_key: str) -> dict:
    """One of the 3 generic channel agents. `priority` is deliberately
    `None` — `alert_routing._PER_SLUG_OVERRIDES` carries a dedicated
    (display-only) row for each of these 3 slugs, consulted before any
    tier default, and the real dispatch path (`_dispatch_channel_agent`)
    never calls `alert_routing.resolve_channels()` for these slugs at
    all (see that function's own docstring)."""
    return {
        "slug": slug, "name": name,
        "description": f"Delivers alerts routed to the {name.split(': ', 1)[-1]} channel.",
        "conditions": _CHANNEL_AGENT_CONDITION,
        "priority": None,
        "actions": [{"type": "render", "render": _CHANNEL_AGENT_RENDER_SENTINEL, "channel_key": channel_key}],
    }


TELEGRAM_CHANNEL_AGENT = _channel_agent_spec("alert-channel-telegram", "Alert channel: Telegram", "telegram")
NTFY_CHANNEL_AGENT = _channel_agent_spec("alert-channel-ntfy", "Alert channel: ntfy", "ntfy")
EMAIL_CHANNEL_AGENT = _channel_agent_spec("alert-channel-email", "Alert channel: Email", "email")


SEEDED_AGENTS = (
    ERROR_AGENT, DEPLOY_SYNC_AGENT, RICH_ALERT_AGENT, SUMMARY_AGENT, BREACH_AGENT,
    VISITOR_REPORT_AGENT, UNROUTED_ALERT_AGENT, MARKET_STATUS_ALERT_AGENT,
    ORDER_CANCELLED_AGENT, AGENT_CLOSE_HOLD_ALERT_AGENT,
    DRAFT_SWEEP_AGENT, BROKER_LOGIN_BLOCKED_AGENT, PNL_RECONCILIATION_AGENT,
    TELEGRAM_CHANNEL_AGENT, NTFY_CHANNEL_AGENT, EMAIL_CHANNEL_AGENT,
)
# `GTT_ORPHAN_CANCELLED_AGENT`/`APP_MESSAGE_AGENT` are deliberately absent
# above — folded into `_COLLAPSED_DETECTOR_SPECS` (2026-11-19, SEED_VERSION
# 10 -> 11). They are still real module-level dicts (read by
# `_COLLAPSED_DETECTOR_SPECS`, `_build_alert_event_dispatch_table()`, and
# several tests), just no longer standalone `Agent` rows — their already-
# seeded DB rows are deactivated (never deleted) by
# `_retire_collapsed_event_agents()` below, which picks both up
# automatically via `_RETIRED_SLUGS`'s union over `_COLLAPSED_DETECTOR_SPECS`.

# The 18 collapsed specs' own slugs — deactivated (never deleted) by
# `_retire_collapsed_event_agents()` on the next `seed_event_agents()`
# run. `seed_event_agents()`'s own insert/update loop only ever touches
# a slug present in `SEEDED_AGENTS` — a slug removed from that tuple is
# otherwise just left alone forever, so without this an already-seeded
# 'active' row for one of these 18 slugs would keep loading in
# `load_agents()` (which filters on `status == 'active'`, not on
# `SEEDED_AGENTS` membership) and double-deliver every one of its
# alert_events alongside the new generic channel agents. Deactivated,
# not deleted: the row (and its `AgentEvent`/audit history, if any) stays
# reversible, and `alert_routing._PER_SLUG_OVERRIDES` still resolves its
# historical channel set correctly for display on the Automation page.
#
# 2026-11 channel-authoring retirement — `action-notify-alert`
# (`ACTION_NOTIFY_AGENT`) is retired the exact same way: removed from
# `SEEDED_AGENTS` above, deactivated by the same
# `_retire_collapsed_event_agents()` pass via this union. Deliberately
# NOT folded into `_COLLAPSED_DETECTOR_SPECS` (see that agent's own
# dict comment for why) — a second, independent retired-slug set kept
# separate so the 16-entry collapsed table's own pinned count is
# untouched by this change.
_NOTIFY_ACTION_RETIRED_SLUGS: frozenset[str] = frozenset({ACTION_NOTIFY_AGENT["slug"]})
_RETIRED_SLUGS: frozenset[str] = (
    frozenset(spec["slug"] for spec in _COLLAPSED_DETECTOR_SPECS)
    | _NOTIFY_ACTION_RETIRED_SLUGS
)


def event_agent_row_fields(
    conditions: dict, events: list, actions: list, *,
    scope: str = "per_account", cooldown_minutes: int = 0,
    trade_mode: str = "live", lifespan_type: str = "persistent",
    priority: "str | None" = None,
) -> dict:
    """Shared Agent-row field shape for kind='event' agents — conditions/
    events/actions/kind plus the defaults a log-driven agent needs for
    the columns the engine still requires (scope/cooldown_minutes/
    trade_mode/lifespan_type are meaningless for dispatch — event agents
    bypass agent_engine.run_cycle() entirely — but the Agent model has no
    NULL-able escape hatch for them).

    `priority` (2026-10 routing-tree plan) is the new `Agent.priority`
    column — the routing-table matcher key `alert_routing.py`'s resolver
    falls back to when no per-slug override exists for this agent's
    slug. `None` for an agent that doesn't set one (every migrated
    seeded agent sets it; a legacy/operator-authored row reads back
    `None`, which the resolver treats as "no tier default either, fall
    through to the catch-all" — never a crash).

    Reused by `seed_event_agents()` (code-seeded built-in agents, which
    default to active+live+per_account) and the agents API's create/update
    path for operator-authored event agents (which pass their own
    scope/cooldown_minutes/trade_mode through instead of these defaults).
    Callers still own `slug` / `name` / `status` / `seed_version`, which
    differ by caller and don't belong in a shared row-shape helper.
    """
    return {
        "conditions": conditions or {}, "events": events or [], "actions": actions or [],
        "kind": "event", "scope": scope, "cooldown_minutes": cooldown_minutes,
        "trade_mode": trade_mode, "lifespan_type": lifespan_type, "priority": priority,
    }


def compute_seed_spec_hash(conditions, events, actions) -> str:
    """sha256 of the (conditions, events, actions) a seed write is about
    to put on a row — stored in `Agent.seed_spec_hash` at write time, and
    recomputed against a row's CURRENT content on the next seed attempt
    to detect an operator edit in between (see `seed_action()`'s
    docstring). `sort_keys=True` makes this stable across dict key
    ordering; `default=str` tolerates any non-JSON-native value the same
    way `log_store.py:row_for()` already does for `extra`.

    Deliberately does NOT hash `priority` (2026-10 routing-tree plan) —
    every row already seeded before this plan has a stored hash computed
    without it; adding `priority` to this function would make that old
    hash mismatch the moment this ships, misclassifying every existing
    seeded row as 'modified_skip' (operator-edited) on the very next
    seed attempt, even though nothing was ever edited. `priority` is
    written unconditionally alongside `conditions`/`events`/`actions` in
    `seed_event_agents()`'s own 'update' branch instead — same atomic
    write, just not part of what this hash protects.
    """
    import hashlib
    import json
    payload = json.dumps(
        {"conditions": conditions or {}, "events": events or [], "actions": actions or []},
        sort_keys=True, default=str,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def seed_action(row, current_version: int = SEED_VERSION) -> str:
    """Decide what seeding does to one agent row: 'insert', 'update',
    'modified_skip', or 'keep'.

    2026-10 fix (council item 3/UX finding): `seed_version` alone does
    NOT protect an operator's UI edit — `update_agent()` never bumps it,
    so a row edited via the Automation page stays at whatever version it
    was last seeded at. The next time `SEED_VERSION` increments for ANY
    unrelated reason, the old logic saw `row.seed_version < current_version`
    and unconditionally overwrote the operator's `conditions`/`events`/
    `actions` back to the hardcoded spec — silently discarding the edit.

    'modified_skip' — `row.seed_version` is behind `current_version`
    (seeding would normally rewrite this row), but the row's CURRENT
    `conditions`/`events`/`actions` no longer hash-match
    `row.seed_spec_hash` (the hash of what seeding last ACTUALLY WROTE
    here) — the row diverged since that write, i.e. an operator edited
    it. The caller must skip the content overwrite for this row.
    `row.seed_spec_hash` is `None` for any row that predates this column
    or was never seeded — treated as "no write history to compare
    against", so it falls through to 'update', identical to this
    function's pre-fix behavior (always update). This is purely
    additive for legacy/pre-migration data.
    """
    if row is None:
        return "insert"
    if int(row.seed_version or 0) >= current_version:
        return "keep"
    stored_hash = getattr(row, "seed_spec_hash", None)
    if stored_hash:
        current_hash = compute_seed_spec_hash(
            getattr(row, "conditions", None), getattr(row, "events", None), getattr(row, "actions", None))
        if current_hash != stored_hash:
            return "modified_skip"
    return "update"


async def seed_event_agents() -> None:
    """Insert missing seeded agents. Rewrite an existing row only when the
    code's seed version is newer AND the row hasn't been operator-
    modified since it was last seeded (see `seed_action()`'s docstring
    for the 'modified_skip' branch)."""
    from backend.api.database import async_session
    from backend.api.models import Agent
    async with async_session() as s:
        for spec in SEEDED_AGENTS:
            problems = validate_seed_spec(spec)
            if problems:
                sys.stderr.write(f"event_agents: seed '{spec.get('slug')}' skipped: {'; '.join(problems)}\n")
                continue
            row = (await s.execute(select(Agent).where(Agent.slug == spec["slug"]))).scalar_one_or_none()
            action = seed_action(row)
            # `spec.get("events", [])` — NOT `spec["events"]` — 2026-10
            # routing-tree plan: every migrated seeded agent's dict no
            # longer carries an `events` key at all (channel selection
            # moved to `alert_routing.py`'s per-slug override table), so
            # a literal `spec["events"]` would raise `KeyError` for every
            # one of them on every startup. `compute_seed_spec_hash()`
            # deliberately still hashes an empty `[]` the same way it
            # always hashed an explicit `events: []` (e.g.
            # `DEPLOY_SYNC_AGENT`/`BREACH_AGENT` before this plan) — the
            # hash's own meaning (detect an operator edit to `conditions`/
            # `events`/`actions` since the last seed write) is unchanged;
            # this migration does not add `priority` to it (see
            # `compute_seed_spec_hash()`'s own docstring for why that
            # would retroactively misclassify every already-seeded row as
            # operator-modified on the next version bump).
            spec_events = spec.get("events", [])
            spec_hash = compute_seed_spec_hash(spec["conditions"], spec_events, spec["actions"])
            if action == "insert":
                s.add(Agent(slug=spec["slug"], name=spec["name"],
                            description=spec.get("description", ""), status="active",
                            seed_version=SEED_VERSION, seed_spec_hash=spec_hash,
                            **event_agent_row_fields(spec["conditions"], spec_events,
                                                      spec["actions"], priority=spec.get("priority"))))
            elif action == "update":
                row.conditions = spec["conditions"]
                row.events = spec_events
                row.actions = spec["actions"]
                row.priority = spec.get("priority")
                row.description = spec.get("description", "")
                row.kind = "event"
                row.seed_version = SEED_VERSION
                row.seed_spec_hash = spec_hash
            elif action == "modified_skip":
                # Bump seed_version so this skip is reported once per
                # code version, not once per restart at the SAME
                # version — `seed_spec_hash` is deliberately left
                # untouched (still the hash of the ORIGINAL seed write)
                # so a FUTURE version bump still correctly detects this
                # same pre-existing operator edit rather than adopting
                # the edited content as a new baseline. `row.priority` is
                # likewise NOT touched here (2026-10 routing-tree plan) —
                # same protection umbrella as `conditions`/`events`/
                # `actions`: nothing about this row's content is rewritten
                # on a 'modified_skip' classification, so this new field
                # needs no separate guard, only the discipline of not
                # adding a `row.priority = ...` line to this branch.
                row.seed_version = SEED_VERSION
                sys.stderr.write(
                    f"event_agents: seed '{spec['slug']}' skipped — row was "
                    f"operator-modified since it was last seeded\n"
                )
                # 2026-10 routing-tree activation plan (Step 6) — the
                # stderr line above is kept (an existing test pins it,
                # and it's still useful on an interactive console), but
                # a startup-time stderr write is otherwise invisible
                # once the process is running as a daemon. Also log a
                # real WARNING through `_EVENTS_LOGGER` (NOT this
                # module's own skip-listed `_logger` — see that
                # variable's own comment — `log_store.py`'s
                # `_SKIP_PREFIXES` would swallow it silently) so a
                # future bump's silent skip shows up in the Log panel.
                # Deliberately NOT tagged with a known alert tag (see
                # `_known_alert_tags()`) and NOT given an `alert_event`
                # — an auto-skipped seed row is an operational/startup
                # notice for the operator to review at their own pace,
                # not something that should page Telegram/ntfy, and an
                # alert-shaped tag here would also risk this record
                # itself being classified "unrouted" by
                # `_looks_alert_shaped()` if no agent's conditions
                # happen to cover it.
                _EVENTS_LOGGER.warning(
                    "event_agents: seed '%s' skipped — row was operator-"
                    "modified since it was last seeded (seed_version bumped "
                    "to %s so this is reported once per code version, not "
                    "once per restart)",
                    spec["slug"], SEED_VERSION,
                )
        await _retire_collapsed_event_agents(s)
        await s.commit()


async def _retire_collapsed_event_agents(s) -> None:
    """2026-10-25 alert-channel collapse — deactivates (never deletes)
    any currently-active `kind='event'` row whose slug is one of the 16
    retired `_RETIRED_SLUGS`. `seed_event_agents()`'s own insert/update
    loop above only ever touches a slug present in `SEEDED_AGENTS` — a
    slug simply removed from that tuple is otherwise never touched
    again, so an already-seeded 'active' row for one of these 16 slugs
    would keep loading in `load_agents()` (filters on `status ==
    'active'`, independent of `SEEDED_AGENTS` membership) and
    double-deliver every one of its alert_events alongside the new
    generic channel agents. A fresh database (where these rows were
    never inserted) makes this a no-op — 0 rows matched. Idempotent:
    re-running against an already-inactive row is a no-op write."""
    from backend.api.models import Agent
    rows = (await s.execute(
        select(Agent).where(Agent.slug.in_(_RETIRED_SLUGS), Agent.status == "active")
    )).scalars().all()
    for row in rows:
        row.status = "inactive"
