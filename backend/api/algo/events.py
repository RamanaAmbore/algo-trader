"""
Agent event dispatcher — sends notifications through configured channels.

Each agent has an `events` list defining which channels to use:
  [{"channel": "telegram", "enabled": true}, {"channel": "email", "enabled": true}]

The alert message always includes the trigger condition text.
"""

import json
from dataclasses import dataclass
from datetime import datetime, timezone

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import is_enabled, resolved_deploy_branch

logger = get_logger(__name__)

# Module-level EventQueue for AgentEvent rows.
# _log_event enqueues here instead of opening a session per row.
# Started at app startup via start_event_queues() in app.py.
from backend.api.persistence.event_queue import EventQueue as _EventQueue

agent_event_queue: _EventQueue  # assigned below after import guard

def _make_agent_event_queue() -> _EventQueue:
    from backend.api.models import AgentEvent
    return _EventQueue(
        AgentEvent,
        name="agent_event",
        batch_size=500,
        flush_interval_s=1.0,
        max_queue=10_000,
        on_full="drop",
    )

agent_event_queue = _make_agent_event_queue()


@dataclass
class EvalResult:
    """Dispatch payload. The v2 grammar engine builds one of these from each
    fire so the existing dispatch() path keeps working unchanged."""
    triggered: bool
    condition_text: str
    detail: dict


def _build_dispatch_email_body(
    agent_name: str,
    agent_id: "int | None",
    sim_tag: str,
    branch: str,
    branch_tag: str,
    ist_display: str,
    condition_text: str,
    sim_mode: bool,
) -> str:
    """Build the HTML email body for an agent dispatch notification.

    2026-11-08 audit fix (item 6) — the bold `{sim_tag}Alert{branch_tag}
    — {agent_name}` lead paragraph used to sit ABOVE the real identity
    line, pushing it to line 2 and duplicating the agent name (once in
    the bold lead, once again in `header_html`). Removed — the real
    identity line (built via `format_notification_header()`, carrying
    both "Agent: {name} (#{id})" AND the dual-tz timestamp) is now the
    lead paragraph, matching every other renderer's "identity is line
    1" convention.

    2026-12-05 email-consistency fix — this was a FOURTH, independently
    hand-built HTML wrapper (plain white body, light red/yellow sim and
    branch banners) not named in the original 3-wrapper diagnosis, but
    the same bug class and a live path: this is the real HTML body for
    every `alert(...)`/custom-message DSL agent fire going through
    `events.dispatch()`'s own `_RECORDED_CHANNELS`/`BREACH_AGENT` route
    (`_render_breach` in `event_agents.py` reads this verbatim off
    `extra["email_body"]`). The old comment's claim that this file's
    "colors stay unchanged — `dispatch_payload()`'s own `email_html`
    output is deliberately discarded here" is now STALE for the SHELL
    (background/banners) — this now reuses the exact same dark-theme
    sim/branch banners `_email_message()` itself uses
    (`_build_email_banners()`), and returns INNER content only, wrapped
    exactly once by `event_agents._send_channel` via the shared
    `_build_email_body()`. It is still true that this function keeps
    building its OWN identity/condition paragraphs rather than reusing
    `dispatch_payload()`'s table-shaped body — that part of the old
    comment is unchanged."""
    import html as _html
    from backend.shared.helpers.alert_utils import (
        format_notification_header, _build_email_banners,
        _EMAIL_AMBER, _EMAIL_TEXT_MUTED,
    )
    banners = _build_email_banners(sim_mode, branch)
    # format_notification_header's output carries both the "Agent:
    # {name} (#{id})" identity line AND the dual-tz timestamp — the one
    # and only identity mention in this body now. `branch_tag` is
    # appended to the FIRST (identity) line only — matching
    # `dispatch_payload()`'s own convention (branch_tag on the identity
    # line, mode/warning on the timestamp line) — so a non-main branch
    # is still visible here, now that the old bold lead paragraph (the
    # only other place it used to appear) is gone.
    header_lines = format_notification_header(agent_name, agent_id, ist_display=ist_display).splitlines()
    if header_lines:
        header_lines[0] = f"{header_lines[0]}{branch_tag}"
    header_html = "<br>".join(_html.escape(line) for line in header_lines)
    # Inner content ONLY — wrapping (dark body, left-aligned content
    # column, optional pill) is deferred to `_build_email_body()`.
    return (
        f"{banners}"
        f"<p><b style='color:{_EMAIL_AMBER}'>{header_html}</b></p>"
        f"<p><b style='color:{_EMAIL_TEXT_MUTED}'>Condition:</b> {condition_text}</p>"
    )


def _build_dispatch_bodies(
    message_text: str, agent, sim_tag: str, branch: str, branch_tag: str,
    ist_display: str, sim_mode: bool,
) -> tuple[str, str, str, str]:
    """Build telegram/ntfy/email bodies for one alert message.

    Shared by the default (condition-text) group and each per-channel
    custom-message record (Sprint 6 `msg=` grammar keyword) so both render
    through identical formatting logic — only the one line that used to
    always be `condition_text` changes.

    2026-11-08 audit fix (item 6) — this used to build its own home-made
    `{sim_tag}Alert{branch_tag} — {agent.name}` lead line, pushing the
    real identity line (from `format_notification_header()`) down to
    line 2 and duplicating the agent name. The telegram/ntfy body now
    routes through `alert_utils.dispatch_payload()` — the shared
    builder every other renderer in this codebase (rich alerts,
    summaries) already uses — so the real identity line genuinely IS
    line 1, with no duplicate. The email SUBJECT is taken from
    `dispatch_payload()`'s own output too, so it matches the
    `"Agent: {name} | {ts}"` shape used elsewhere and carries a
    timestamp for the first time. The email BODY is still built by
    `_build_dispatch_email_body()` (this file's own distinctly-styled
    banners, NOT `dispatch_payload()`'s), so its colors stay unchanged —
    `dispatch_payload()`'s own `email_html` output is deliberately
    discarded here.
    """
    from backend.shared.helpers.alert_utils import dispatch_payload
    p = dispatch_payload(
        "alert", ist_display, f"Condition: {message_text}", email_table_html="",
        subject_detail=agent.name, sim_mode=sim_mode,
        agent_name=agent.name, agent_id=agent.id,
    )
    telegram_body = p["telegram_msg"]
    # Dedicated ntfy body — kept a separate variable (not just an alias for
    # telegram_body) even though the content is identical today. ntfy has no
    # HTML rendering; message_text is operator/user-authored (e.g.
    # "pnl < -5000") and must never be run through an HTML-tag-stripping
    # regex, since a bare comparison operator would be misread as a tag
    # boundary. Keeping this independent means if telegram_body ever grows
    # HTML styling (as alert_utils._dispatch's equivalent string did), ntfy
    # can't silently inherit literal <b>/<code> tags — see
    # backend/shared/helpers/alert_utils.py:_html_to_plain for the sibling
    # fix on that path.
    ntfy_body = p["telegram_msg"]
    email_subject = p["email_subject"]
    email_body = _build_dispatch_email_body(
        agent.name, agent.id, sim_tag, branch, branch_tag, ist_display, message_text, sim_mode
    )
    return telegram_body, ntfy_body, email_subject, email_body


def _describe_action_params(params: dict, keys: tuple[str, ...]) -> list[str]:
    """Render up to the given param keys (in order) as plain values,
    skipping any key that's absent/None/empty. A dict value (e.g. a
    `{"$row": "symbol"}` matched-row marker, or any other structured
    param) renders as `<name>` using its own first value rather than a
    raw Python repr, since this text can reach an operator-facing
    channel body."""
    out = []
    for k in keys:
        v = params.get(k)
        if v in (None, ""):
            continue
        if isinstance(v, dict):
            out.append(f"<{next(iter(v.values()), k)}>")
        else:
            out.append(str(v))
    return out


def _describe_action_place_order(action_type: str, params: dict) -> str:
    bits = _describe_action_params(params, ("side", "qty", "lots", "symbol"))
    label = " ".join(bits)
    price = params.get("price")
    if price not in (None, ""):
        label = f"{label} @ {price}".strip()
    return f"{label} (order)".strip() if label else "order"


def _describe_action_close_position(action_type: str, params: dict) -> str:
    bits = _describe_action_params(params, ("symbol",))
    return f"closed {bits[0]} (close_position)" if bits else "close_position"


def _describe_action_chase_close(action_type: str, params: dict) -> str:
    scope = params.get("scope") or params.get("account") or "total"
    return f"chase-close {scope} (chase_close_positions)"


def _describe_action_cancel_all_orders(action_type: str, params: dict) -> str:
    scope = params.get("scope") or params.get("account") or "total"
    return f"cancel all orders {scope} (cancel_all_orders)"


def _describe_action_order_ref(action_type: str, params: dict) -> str:
    bits = _describe_action_params(params, ("broker_order_id",))
    return f"{action_type}({bits[0]})" if bits else action_type


def _describe_action_expiry_auto_close(action_type: str, params: dict) -> str:
    bits = _describe_action_params(params, ("exchange",))
    return f"expiry-close {bits[0]} (expiry_auto_close)" if bits else "expiry_auto_close"


def _describe_action_generic(action_type: str, params: dict) -> str:
    # Generic fallback — type(key=val, ...) for anything not special-cased
    # below (log, help, set_flag, monitor_order, deactivate_agent,
    # send_summary, or any future/custom token), using up to the first 3
    # params verbatim, in whatever order the stored dict carries them.
    if not params:
        return action_type
    parts = [f"{k}={v}" for k, v in list(params.items())[:3]]
    return f"{action_type}({', '.join(parts)})"


# action_type -> renderer. A plain dispatch dict instead of an if/elif
# chain — keeps _describe_action's own complexity at O(1) regardless of
# how many action types gain a special-cased phrasing later (CC gate,
# 2026-10-13: the if/elif form graded D(21); this form is C or better).
_ACTION_DESCRIBERS = {
    "place_order": _describe_action_place_order,
    "order": _describe_action_place_order,
    "close_position": _describe_action_close_position,
    "chase_close": _describe_action_chase_close,
    "chase_close_positions": _describe_action_chase_close,
    "cancel_all_orders": _describe_action_cancel_all_orders,
    "cancel_order": _describe_action_order_ref,
    "modify_order": _describe_action_order_ref,
    "expiry_auto_close": _describe_action_expiry_auto_close,
}


def _describe_action(action: dict) -> str:
    """Render one `agent.actions` entry (`{"type": ..., "params": {...}}`)
    as a short, human-readable summary for the action-aware default ALERT
    message (Part A, 2026-10-12). Dispatches to a per-type renderer via
    `_ACTION_DESCRIBERS` for the handful of common action types (a
    natural phrasing each); anything else falls back to
    `_describe_action_generic`'s `type(key=val, ...)` rendering using
    whatever params exist — this is deliberately NOT a full per-type
    registry, just these ~8 common cases plus one fallback.

    `agent.actions` here is the AGENT'S OWN COMPILED (not yet resolved/
    executed) action list — dispatch() runs before execute() for every
    survivor entry (agent_engine.py:_ae_dispatch_survivor_entry), so a
    param may still carry a raw `token_ref_ok` expression string or a
    `$row` matched-row marker rather than its final resolved value. This
    only renders what's already present in the stored params, same as
    every other fallback in this function — no I/O, no DB.

    Never masks account text itself — the caller (`_describe_actions`)
    masks the FULLY JOINED description text once, via the same
    `mask_account_in_text()` chokepoint every other alert surface already
    uses (see event_agents.py `_render_error`/`_gate_passes`).
    """
    if not isinstance(action, dict):
        return ""
    action_type = action.get("type") or ""
    params = action.get("params") if isinstance(action.get("params"), dict) else {}
    describer = _ACTION_DESCRIBERS.get(action_type, _describe_action_generic)
    return describer(action_type, params)


def _describe_actions(actions: "list | None") -> str:
    """Render an agent's full `DO` action list as one short summary,
    for the action-aware no-`msg=` default ALERT message (Part A,
    2026-10-12 — see docs/specs and the plan file's "Alert/notify
    messaging" section). Multiple actions join with '; '.

    Returns "" for an empty/absent action list (ALERT-only / event-kind
    agents with no DO clause) — the caller must then fall back to
    EXACTLY today's condition-breach-only text, no appended "()" noise.

    Masking: the joined text is passed through `mask_account_in_text()` —
    the SAME chokepoint `event_agents.py`'s `_render_error`/`_gate_passes`
    already use to scrub free-form alert text — before being returned, so
    a raw account code in an action's own `account=` param (e.g.
    `order(account="ZG0790", ...)`) can never reach an operator-facing
    channel body unmasked. No second/new masking mechanism is introduced.
    """
    if not actions:
        return ""
    try:
        descs = [d for d in (_describe_action(a) for a in actions) if d]
    except TypeError:
        # Defensive: a non-list-like `actions` (e.g. an unconfigured test
        # double that doesn't support iteration) degrades to "no actions"
        # rather than raising out of the alert-dispatch path.
        return ""
    if not descs:
        return ""
    from backend.shared.helpers.utils import mask_account_in_text
    return mask_account_in_text("; ".join(descs)) or ""


def _default_message_text(condition_text: str, action_desc: str) -> str:
    """Combine the condition-breach text with the action-aware summary
    for the no-`msg=` default ALERT body. Either half may be empty
    (no action_desc -> byte-identical to pre-change behavior; no
    condition_text -> action_desc alone, no stray leading separator)."""
    if condition_text and action_desc:
        return f"{condition_text} — {action_desc}"
    return action_desc or condition_text


def _resolve_given_message(value, agent, context: "dict | None"):
    """Resolve a channel's `message` value when it's a `{"$given":
    "<name>"}` marker (Part 2 of the RamboQL GIVEN upgrade — parallel to
    `actions.py`'s existing `{"$row": "<name>"}` marker) against
    `context["given"][agent.id]` — the per-agent bindings dict
    `agent_engine._cycle_evaluate_given_bindings` computed once this
    tick, BEFORE this agent's condition was evaluated.

    A plain string (or anything else that isn't the single-key `$given`
    marker dict) passes through unchanged — this is a true no-op for
    every channel that doesn't reference an operator-based GIVEN
    binding by name (every channel today).

    An unresolved reference (name never defined, or its own evaluation
    failed/was skipped this tick) logs a warning and returns `None` —
    the caller then falls back to the ordinary condition-text default
    message, the same "treat as unresolved" contract used elsewhere in
    this evaluator, rather than sending a broken/blank alert message.

    Masking: the resolved value is masked via `mask_account_in_text()`
    before returning — this is the ONE shared resolver every `{"$given":
    name}` ALERT-message marker goes through, whether reached via the
    ordinary `dispatch()` path (log/websocket/inapp, and telegram/email/
    ntfy for a non-rich agent) or the rich-alert override
    (`agent_engine._v2_rich_alert_custom_message`) — masking HERE means
    every one of those channels gets it for free, from one call site.
    Deliberately NOT applied inside `agent_engine._given_resolve_parts`
    (where a `parts`-array binding's string actually gets built) —
    that same resolved value is also what a `{"$given": name}` DO-action
    param reads via `actions.py:resolve_given_ref_params`, which must
    stay raw (same contract as the existing `{"$row": name}` marker) so
    a legitimate account-shaped string can still reach a string-typed
    action param uncorrupted. Masking only at the point text becomes an
    alert MESSAGE, never at binding-storage time, is the deliberate
    design here.
    """
    from backend.shared.helpers.utils import mask_account_in_text

    if not (isinstance(value, dict) and len(value) == 1 and "$given" in value):
        return value
    name_raw = value["$given"]
    # The frontend compiler always lowercases a $given reference (a
    # binding's own `name` field preserves the operator's original
    # typed case, but every REFERENCE to it is `.toLowerCase()`'d) —
    # `agent_engine._cycle_evaluate_given_bindings` stores under
    # `name.lower()` for exactly this reason; lowercase here too.
    name = name_raw.lower() if isinstance(name_raw, str) else name_raw
    bindings = ((context or {}).get("given") or {}).get(getattr(agent, "id", None)) or {}
    if name not in bindings or bindings[name] is None:
        logger.warning(
            f"Agent [{getattr(agent, 'slug', '?')}]: ALERT message references "
            f"GIVEN label '{name}', which did not resolve this tick — "
            f"falling back to the default message"
        )
        return None
    resolved = bindings[name]
    if isinstance(resolved, str):
        text = resolved
    elif isinstance(resolved, float) and resolved.is_integer():
        # Same whole-number formatting rule as agent_engine's
        # `_given_format_part_value` (deliberately duplicated rather
        # than importing agent_engine from here — a one-line rule, not
        # worth a cross-module coupling) — a whole-number float renders
        # without a trailing `.0` (e.g. `-60000.0` -> `"-60000"`), so a
        # bare operator-expression binding used directly as `msg=`
        # formats identically to the same value threaded through a
        # `parts`-array binding.
        text = str(int(resolved))
    else:
        text = str(resolved)
    return mask_account_in_text(text) or text


def _classify_recorded_channel(
    ch: dict, agent, eval_result, condition_text: str, branch_tag: str, sim_mode: bool,
    context: "dict | None" = None,
) -> "tuple | None":
    """Build one channel's resolved record for the _RECORDED_CHANNELS path.

    Returns None when the channel's tags don't match this fire. Otherwise
    returns (custom_message_or_None, rec_ch). custom_message is None when
    this channel carries no operator-authored `message` override (an empty
    string normalizes to None too) — the caller groups every such channel
    into ONE shared logger.info() record, byte-identical to the
    pre-grouping (Sprint 6) behaviour. A channel with a real custom message
    gets its own separate record (built by the caller via
    _build_dispatch_bodies) instead of sharing the condition_text body.
    """
    if not _tags_match(ch, eval_result):
        return None
    rec_ch = {k: v for k, v in ch.items() if k in ("channel", "priority", "tags", "message")}
    custom_message = rec_ch.pop("message", None) or None
    if custom_message is not None:
        # Part 2 (RamboQL GIVEN upgrade) — a `{"$given": "<name>"}` marker
        # resolves to a real value here; a plain string passes through
        # unchanged (every channel predating this feature).
        custom_message = _resolve_given_message(custom_message, agent, context)
    # Tier-driven ntfy priority default — only when the operator hasn't
    # hand-configured an explicit priority for this channel, and only for
    # ntfy (telegram/email sends don't accept a priority kwarg; injecting
    # one there would make every send silently fail). `agent` here is the
    # REAL firing Agent row (not a dispatching meta-agent), so `.tier`
    # genuinely reflects this alert's severity.
    if rec_ch.get("channel") == "ntfy" and not rec_ch.get("priority"):
        from backend.shared.helpers.alert_utils import _TIER_TO_NTFY_PRIORITY
        tier_priority = _TIER_TO_NTFY_PRIORITY.get(getattr(agent, "tier", None))
        if tier_priority:
            rec_ch["priority"] = tier_priority
    rec_ch = rec_ch | {"enabled": True, "gate": True}
    if rec_ch.get("channel") == "log":
        # event_agents.py's `log` CHANNELS entry has no per-channel render
        # output of its own (BREACH_AGENT's renderer only carries the
        # SHARED telegram/ntfy/email bodies) — so the fully rendered log
        # line, plus the fields the old events.py `_log_channel` used
        # (agent slug, sim_mode), are pre-baked onto this channel's own
        # record here and read back by event_agents._send_channel's "log"
        # branch. Deliberately omits "alert_event" from anything this
        # produces downstream — event_agents._send_log_channel's own
        # logger.warning call must never carry "alert_event": "breach" or
        # it would re-match BREACH_AGENT's own condition on the next log
        # flush and loop forever.
        log_msg_text = custom_message if custom_message is not None else condition_text
        log_sim_tag = "[SIM] " if sim_mode else ""
        rec_ch["log_line"] = (
            f"{log_sim_tag}ALERT [{agent.slug}]{branch_tag}: {agent.name} — {log_msg_text}"
        )
        rec_ch["log_agent_slug"] = agent.slug
        rec_ch["log_sim_mode"] = bool(sim_mode)
    # Put a REAL (non-empty) custom message back on the record — popped
    # above only to decide grouping, but an operator reading `channels` in
    # a persisted agent_events row should still see which message this
    # channel actually rendered. A messageless channel's record keeps no
    # "message" key at all (byte-identical to pre-Sprint-6 shape).
    if custom_message is not None:
        rec_ch["message"] = custom_message
    return custom_message, rec_ch


def _emit_breach_record(
    agent, branch_tag: str, condition_text: str, channels: list,
    telegram_body: str, ntfy_body: str, email_subject: str, email_body: str,
    sim_mode: bool,
) -> None:
    """One 'ALERT recorded' log line — the single hand-off point into
    event_agents.py's BREACH_AGENT renderer. Shared by the default
    (messageless) group and each per-channel custom-message record so
    both paths produce byte-identical extra shapes (only `channels` /
    the three body fields differ).

    `tier` (2026-10-24, grammar-unification Design item 0.C) — the REAL
    firing agent's own tier, same field `_v2_send_rich_alert()` already
    carries for RICH_ALERT_AGENT (see CLAUDE.md's "Rich-alert ntfy
    priority must come from the REAL triggering agent's tier" fix).
    `event_agents.py:_rec_tracked_ntfy_priority()` reads
    `extra['tier']` from ANY record, not just RICH_ALERT_AGENT's —
    before this field existed here, a channel with no explicit
    `priority` of its own fell back to `_send_channel`'s OWN agent
    param, which for this path is the generic BREACH_AGENT dispatcher,
    not the real firing agent. This was effectively dormant for
    `kind='cycle'` agents before Design item 0.C: `skip_channels`
    always excluded telegram/email/ntfy for a cycle-agent fire (since
    `_v2_send_rich_alert`'s own `rich_sent` was unconditionally True
    whenever it had any rows to render), so this path never actually
    delivered ntfy for a cycle agent at all. Item 0.C's explicit-alert
    path (and the preamble `alert`/`log` entries) are the first real
    callers that can reach here with ntfy NOT skipped."""
    logger.info(
        f"ALERT recorded [{agent.slug}]{branch_tag}: {agent.name}",
        extra={
            "tags": ["agent"], "alert_event": "breach", "agent_slug": agent.slug,
            "agent_name": agent.name, "agent_id": agent.id, "condition_text": condition_text,
            "channels": channels, "telegram_body": telegram_body,
            "ntfy_body": ntfy_body, "email_subject": email_subject,
            "email_body": email_body, "sim_mode": bool(sim_mode),
            "tier": getattr(agent, "tier", None),
        },
    )


async def dispatch(agent, eval_result, broadcast_fn=None, sim_mode: bool = False,
                   skip_channels: frozenset = frozenset(), context: "dict | None" = None):
    """
    Send alert through all enabled channels for an agent.

    Args:
        agent: Agent DB row
        eval_result: EvalResult built by the v2 agent engine when a condition fires
        broadcast_fn: optional WebSocket broadcast function
        context:     the same dict run_cycle passed into the evaluator —
                     needed ONLY to resolve a `{"$given": "<name>"}`
                     custom-message marker (Part 2 of the RamboQL GIVEN
                     upgrade) via `context["given"][agent.id]`. `None`
                     (the default) is fine for every caller that doesn't
                     use GIVEN — `_resolve_given_message` degrades to
                     "unresolved" (falls back to the condition-text
                     default) rather than raising.
        sim_mode:    when True every surface (subjects, preambles, logs) is
                     prefixed with SIMULATOR so simulated fires are never
                     confused with real ones.

    Alert message format (same across channels):
        Alert [branch] — <Agent Name>
        Condition: <condition_text>

    The branch tag is shown only on non-main deploys.

    A channel entry carrying a `message` key (set by the frontend CLI
    compiler's `msg=` keyword) gets ITS OWN separate alert record, rendered
    from that message text instead of condition_text — see
    _classify_recorded_channel / _build_dispatch_bodies. Every other
    channel (the majority of production traffic) still shares ONE record,
    byte-identical to pre-Sprint-6 output.
    """
    if not is_enabled('agent_alerts'):
        return

    from backend.shared.helpers.date_time_utils import timestamp_display

    branch = resolved_deploy_branch()
    branch_tag = f" [{branch}]" if branch != "main" else ""
    sim_tag    = "SIMULATOR " if sim_mode else ""
    ist_display = timestamp_display()
    condition_text = eval_result.condition_text or ""

    # Part A (2026-10-12) — action-aware default message. Only affects the
    # SHARED/default body built here (messageless telegram/email/ntfy/log
    # channels, plus websocket/inapp's own direct dispatch below) — a
    # channel/clause with an explicit `msg=` never reaches this variable at
    # all; it renders from `custom_message` via the separate loop further
    # down, byte-identical to pre-change behavior. `condition_text` itself
    # (used for persistence, websocket/inapp's "condition" field, and
    # _tags_match) is deliberately left unchanged.
    action_desc = _describe_actions(getattr(agent, "actions", None))
    default_message_text = _default_message_text(condition_text, action_desc)

    telegram_body, ntfy_body, email_subject, email_body = _build_dispatch_bodies(
        default_message_text, agent, sim_tag, branch, branch_tag, ist_display, sim_mode,
    )

    # Resolve any `{"$ref": "<notify-fragment>"}` entries against the
    # fragment registry. Plain `{channel, enabled}` entries pass through
    # unchanged. Missing refs log a warning and are skipped — the rest
    # of the channels still fire.
    from backend.api.algo.template_registry import resolve_events
    channels = resolve_events(agent.events if isinstance(agent.events, list) else [])

    # Telegram, email, ntfy, and log are sent by the event path from one or
    # more tagged records (grouped by message — see _classify_recorded_
    # channel), so their text and routing are decided in one place.
    # Websocket and in-app stay here: they are UI broadcasts, not something
    # the log-driven BREACH_AGENT renderer delivers.
    recorded_channels = []
    custom_channels: list[tuple[str, dict]] = []
    for ch in channels:
        if not ch.get("enabled", False):
            continue
        if ch.get("channel") in skip_channels:
            continue
        if ch.get("channel") in _RECORDED_CHANNELS:
            classified = _classify_recorded_channel(
                ch, agent, eval_result, condition_text, branch_tag, sim_mode,
                context=context,
            )
            if classified is not None:
                custom_message, rec_ch = classified
                if custom_message is None:
                    recorded_channels.append(rec_ch)
                else:
                    custom_channels.append((custom_message, rec_ch))
            continue
        try:
            await _dispatch_channel(
                ch, agent, telegram_body, email_subject, email_body,
                condition_text, ist_display, eval_result, broadcast_fn,
                sim_mode, branch, branch_tag, ntfy_body=ntfy_body,
            )
        except Exception as e:
            logger.error(f"Agent event dispatch failed ({ch.get('channel', '')}): {e}")

    if recorded_channels:
        _emit_breach_record(
            agent, branch_tag, condition_text, recorded_channels,
            telegram_body, ntfy_body, email_subject, email_body, sim_mode,
        )

    for custom_message, rec_ch in custom_channels:
        msg_telegram_body, msg_ntfy_body, _msg_subject, msg_email_body = _build_dispatch_bodies(
            custom_message, agent, sim_tag, branch, branch_tag, ist_display, sim_mode,
        )
        _emit_breach_record(
            agent, branch_tag, condition_text, [rec_ch],
            msg_telegram_body, msg_ntfy_body, email_subject, msg_email_body, sim_mode,
        )

    # Persist to agent_events table (sim_mode flag flows through)
    await _log_event(agent, "triggered", condition_text, eval_result.detail,
                     sim_mode=sim_mode)


_RECORDED_CHANNELS = frozenset({"telegram", "email", "ntfy", "log"})


def _tags_match(ch: dict, eval_result) -> bool:
    wanted = set(ch.get("tags") or [])
    if not wanted:
        return True
    matched = {t for m in (eval_result.detail or {}).get("matches", []) for t in (m.get("tags") or [])}
    return bool(wanted & matched)


# `_broadcast_websocket` / `_broadcast_inapp` RELOCATED to
# backend/api/algo/grammar_tokens/channel_websocket.py /
# grammar_tokens/channel_inapp.py (Wave 1, DSL-token-unification plan,
# Part B — channels). Imported immediately below so `_dispatch_channel`
# below keeps calling the identical function objects.
from backend.api.algo.grammar_tokens.channel_websocket import _broadcast_websocket  # noqa: E402
from backend.api.algo.grammar_tokens.channel_inapp import _broadcast_inapp  # noqa: E402


async def _dispatch_channel(
    ch: dict, agent, telegram_body: str, email_subject: str,
    email_body: str, condition_text: str, ist_display: str,
    eval_result, broadcast_fn, sim_mode: bool, branch: str, branch_tag: str,
    ntfy_body: str | None = None,
) -> None:
    """Route one channel event. Raises on error — caller wraps in try/except.

    Only ever reached for `websocket`/`inapp` — `dispatch()`'s own loop
    routes any channel named telegram/email/ntfy/log (`_RECORDED_
    CHANNELS`) through `_classify_recorded_channel()` and an
    unconditional `continue` before this function is ever called (see
    that loop's own comment). The telegram/email/ntfy branches that
    used to live here were therefore dead code and were removed
    (2026-11-03) — confirmed via a repo-wide grep showing this was
    their only call site.

    `telegram_body`/`email_subject`/`email_body`/`ntfy_body`/
    `branch_tag` stay in the signature for call-site/positional-arg
    stability (this is still the one function both live branches below
    are reached through) even though neither live branch reads
    `email_subject`/`email_body`/`ntfy_body`, and only `inapp` reads
    `branch`/`ist_display`.
    """
    channel = ch.get("channel", "")
    if not _tags_match(ch, eval_result):
        return
    if channel == "websocket" and broadcast_fn:
        _broadcast_websocket(broadcast_fn, agent, telegram_body, condition_text, sim_mode)
    elif channel == "inapp" and broadcast_fn:
        _broadcast_inapp(broadcast_fn, agent, condition_text, eval_result, ist_display, sim_mode, branch)


async def log_event(agent, event_type: str, condition_text: str = "",
                    detail: dict = None, sim_mode: bool = False):
    """Convenience wrapper for logging agent events."""
    await _log_event(agent, event_type, condition_text, detail, sim_mode=sim_mode)


async def _log_event(agent, event_type: str, condition_text: str = "",
                     detail: dict = None, sim_mode: bool = False):
    """Enqueue an agent_events row for batched INSERT (1 s flush cycle).

    No longer opens a session per call — `agent_event_queue` coalesces
    N fires per cycle into one bulk INSERT so run_cycle() bursts don't
    generate N individual round-trips.
    """
    try:
        await agent_event_queue.enqueue(
            agent_id=agent.id,
            event_type=event_type,
            trigger_condition=condition_text,
            detail=json.dumps(detail) if detail else None,
            sim_mode=sim_mode,
        )
    except Exception as e:
        logger.error(f"Agent event enqueue failed: {e}")
