import re
import socket as _socket

from google import genai
from google.genai import types

from backend.shared.helpers.date_time_utils import timestamp_indian, timestamp_est
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.settings import get_int
from backend.shared.helpers.utils import secrets, ramboq_config, is_enabled

logger = get_logger(__name__)

# Force IPv4 for Google API hosts. The server binds per-account IPv6 addresses
# for Kite routing; those addresses don't have public egress to Google, so the
# SDK's default IPv6 preference makes generate_content hang. Scoping the
# override to *googleapis.com keeps Kite's IPv6 binding untouched.
_orig_getaddrinfo = _socket.getaddrinfo

def _getaddrinfo_v4_for_google(host, port, family=0, type=0, proto=0, flags=0):
    if host and 'googleapis.com' in str(host):
        family = _socket.AF_INET
    return _orig_getaddrinfo(host, port, family, type, proto, flags)

_socket.getaddrinfo = _getaddrinfo_v4_for_google


def _extract_underlying(tradingsymbol):
    """Extract the underlying from a Kite tradingsymbol (e.g. NIFTY25APR22500CE → NIFTY)."""
    m = re.match(r'^([A-Z]+)', tradingsymbol or '')
    return m.group(1) if m else tradingsymbol


def _holding_row_line(row) -> "tuple[str, str] | None":
    """Format one holdings row as a text line. Returns (line, sym) or None to skip."""
    sym = row.get('tradingsymbol', '')
    if not sym:
        return None
    qty = int(row.get('quantity', 0) or 0)
    if qty == 0:
        return None
    # 2026-10 audit fix: `fetch_holdings()` (backend/brokers/broker_apis.py)
    # renames the raw broker column 'close_price' -> 'prev_close' as part
    # of the prev_close/ltp invariant (see CLAUDE.md "close_price / ltp
    # invariant"), so by the time this row reaches genai_api.py the
    # 'close_price' key is simply absent -- `row.get('close_price', 0)`
    # always fell through to 0, sending every holding to Gemini with
    # ltp=₹0.00. The live current-price column is 'last_price' (current
    # LTP), NOT 'prev_close' (prior session's close -- a different,
    # intentionally-stale figure that would be semantically wrong here
    # too). Mirrors the fallback chain `_position_row_line` already uses
    # a few lines below, which is why that sibling function was never
    # broken by the same rename.
    ltp     = float(row.get('close_price', 0) or row.get('last_price', 0) or 0)
    avg     = float(row.get('average_price', 0) or 0)
    pnl     = float(row.get('pnl', 0) or 0)
    day_chg = float(row.get('day_change_val', 0) or 0)
    day_pct = float(row.get('day_change_percentage', 0) or 0)
    line = (
        f"    • {sym} (holding) qty={qty} avg=₹{avg:.2f} ltp=₹{ltp:.2f} "
        f"pnl=₹{pnl:,.0f} day_change=₹{day_chg:,.0f} ({day_pct:+.1f}%)"
    )
    return line, sym


def _position_row_line(row) -> "tuple[str, str, str] | None":
    """Format one positions row as a text line. Returns (line, sym, underlying) or None to skip."""
    sym = row.get('tradingsymbol', '')
    if not sym:
        return None
    qty = int(row.get('quantity', 0) or 0)
    if qty == 0:
        return None
    ltp       = float(row.get('close_price', 0) or row.get('last_price', 0) or 0)
    avg       = float(row.get('average_price', 0) or 0)
    pnl       = float(row.get('pnl', 0) or 0)
    direction = 'long' if qty > 0 else 'short'
    underlying = _extract_underlying(sym)
    line = (
        f"    • {sym} ({direction} position) qty={qty} avg=₹{avg:.2f} "
        f"ltp=₹{ltp:.2f} pnl=₹{pnl:,.0f}"
    )
    return line, sym, underlying


def _portfolio_holdings_lines(fetch_holdings) -> tuple[list[str], set[str]]:
    """Build text lines + underlying set from all holdings dataframes."""
    lines: list[str] = []
    underlyings: set[str] = set()
    for df in fetch_holdings():
        if df.empty:
            continue
        for _, row in df.iterrows():
            result = _holding_row_line(row)
            if result is None:
                continue
            line, sym = result
            lines.append(line)
            underlyings.add(sym)
    return lines, underlyings


def _portfolio_positions_lines(fetch_positions) -> tuple[list[str], set[str]]:
    """Build text lines + underlying set from all positions dataframes."""
    lines: list[str] = []
    underlyings: set[str] = set()
    for df in fetch_positions():
        if df.empty:
            continue
        for _, row in df.iterrows():
            result = _position_row_line(row)
            if result is None:
                continue
            line, sym, underlying = result
            lines.append(line)
            underlyings.add(underlying)
            underlyings.add(sym)
    return lines, underlyings


def _get_portfolio_details():
    """Get portfolio holdings + positions with P&L details for the market report prompt."""
    try:
        from backend.brokers.broker_apis import fetch_holdings, fetch_positions
        h_lines, h_under = _portfolio_holdings_lines(fetch_holdings)
        p_lines, p_under = _portfolio_positions_lines(fetch_positions)
        lines      = h_lines + p_lines
        underlyings = h_under | p_under
        logger.info(f"Portfolio for market report: {len(lines)} instruments, {len(underlyings)} underlyings")
        return (
            '\n'.join(lines) if lines else "    • (no current holdings/positions)",
            sorted(underlyings),
        )
    except Exception as e:
        logger.warning(f"Failed to fetch portfolio details: {e}")
        return "    • (no current holdings/positions)", []


def _generate_content_retry_on():
    from google.genai import errors as genai_errors
    return (genai_errors.ServerError,)


def _generate_content(client, **kwargs):
    """Gemini generate_content with retry-then-escalate on server-side errors (503 high demand)."""
    from backend.shared.helpers.recovery import recoverable
    call = recoverable("gemini.generate_content", attempts=3, backoff_s=2.0,
                       retry_on=_generate_content_retry_on())(
        lambda: client.models.generate_content(**kwargs))
    return call()


def _clean_genai_markdown(resp: str) -> str:
    """Strip markdown emphasis markers + normalize list bullets so raw
    Gemini output renders cleanly. Shared by `get_market_update` and
    `get_market_outlook` so the two never drift into two independently
    maintained copies of the same cleanup regex block."""
    resp = re.sub(r'\*\*([^*]+)\*\*', r'\1', resp)           # **bold** → bold
    resp = resp.replace('**', '')                             # drop stray **
    resp = re.sub(r'\*(\S(?:[^*\n]*?\S)?)\*', r'\1', resp)   # *text* → text
    resp = re.sub(r'(?<!\w)_(\S(?:[^_\n]*?\S)?)_(?!\w)', r'\1', resp)  # _text_ → text
    # Normalize all list markers: leading spaces + * or - or • + any ws → "* "
    resp = re.sub(r'(?m)^[ \t]*[-*•][ \t]+', '* ', resp)
    # But region/category headings (India:, Global:, Asia:, etc.) should
    # render as plain headings, not bullets.
    resp = re.sub(
        r'(?im)^\*\s+((?:india|global|asia|europe|us|usa|commodities|currencies|crypto(?:s|currencies)?|indices|summary|outlook|fii|dii)\b[A-Za-z /&\-]*:)',
        r'\1', resp,
    )
    return resp


def get_market_update(strict: bool = False):
    """
    Return the AI-generated market report.

    Default (strict=False): on any failure (genai disabled, not prod-capable,
    empty response, exception) returns the YAML static fallback.
    strict=True: return None in those failure cases so callers can decide
    what to show rather than serving stale static content.
    """
    now = timestamp_indian()
    now_est = timestamp_est()
    formatted_ist = now.strftime('%a, %b %d, %Y, %I:%M %p IST')
    formatted_est = now_est.strftime('%a, %b %d, %Y, %I:%M %p %Z')
    logger.info(f'GenAI for market update invoked at {formatted_ist}')

    message = f"Market Report — {formatted_ist} | {formatted_est}"
    fallback = None if strict else ramboq_config['market'].replace("Market Report", message)

    if not is_enabled('genai'):
        logger.info("GenAI skipped — disabled for this environment")
        return fallback

    try:
        client = genai.Client(api_key=secrets["gemini_api_key"])

        # Dynamically inject portfolio with P&L details from holdings + positions
        portfolio_text, underlyings = _get_portfolio_details()
        user_msg = ramboq_config['genai_user_msg'].replace('{{PORTFOLIO_SYMBOLS}}', portfolio_text)
        # Add underlyings list for the model to focus on
        underlying_list = ', '.join(underlyings[:50]) if underlyings else 'none'
        user_msg += f"\n\nKey underlyings to cover (include any major price movements, news, or corporate actions): {underlying_list}"

        prompt = (
            f"Current date and time: {formatted_ist} IST | {formatted_est} EST\n\n"
            f"{user_msg}"
        )

        # gemini-2.5-flash consumes part of max_output_tokens on internal "thinking"
        # before emitting the answer. Cap thinking to a small budget so the full
        # response fits within max_output_tokens — otherwise the market report
        # gets truncated mid-sentence.
        response = _generate_content(
            client,
            model=ramboq_config.get('genai_model', 'gemini-2.5-flash'),
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=ramboq_config['genai_system_msg'],
                tools=[types.Tool(google_search=types.GoogleSearch())],
                temperature=float(ramboq_config['genai_temperature']),
                max_output_tokens=int(ramboq_config['genai_max_tokens']),
                thinking_config=types.ThinkingConfig(
                    thinking_budget=get_int(
                        'genai.thinking_budget',
                        int(ramboq_config.get('genai_thinking_budget', 512))),
                ),
            ),
        )

        resp = response.text
        if not resp:
            logger.warning("Gemini returned empty response — using fallback")
            return fallback

        resp = _clean_genai_markdown(resp)

        logger.info(resp)
        return resp

    except Exception as e:
        from backend.shared.helpers.recovery import already_logged
        if not already_logged(e):
            logger.error(f"Gemini market update failed: {e}")
        return fallback


def get_market_outlook(market_content: "str | None", recent_headlines: "list[str] | None" = None):
    """
    Return a Gemini-generated QUALITATIVE month-ahead market outlook/thesis:
    directional bias + named catalysts/risks per asset class (NSE/Nifty
    index, gold, silver, copper, crude oil, USD/INR, major stock/sector
    themes), and how the CURRENT held positions/holdings
    (`_get_portfolio_details()`) would likely be affected. The prompt
    explicitly instructs Gemini NOT to give numeric price-point forecasts
    — qualitative direction/thesis with named reasons only.

    Pure function, caller supplies DB-derived context — this function does
    NOT itself query the DB for `market_content`/`recent_headlines`
    (consistent with `_get_portfolio_details` already being a caller-
    supplied-context helper rather than this function reaching into the
    DB itself). `market_content` is that day's already-generated
    MarketReport content; `recent_headlines` is a list of recent headline
    title strings (display-window news).

    There is no YAML static fallback for this content (unlike
    `get_market_update`) — returns None on ANY failure (genai disabled,
    not prod-capable, empty response, exception) so callers decide what
    to show (the live route is DB-read-only and never calls this
    directly; only the background daily-refresh cycle does, and it
    already has its own retry-until-08:00 logic for a None result).
    """
    now = timestamp_indian()
    now_est = timestamp_est()
    formatted_ist = now.strftime('%a, %b %d, %Y, %I:%M %p IST')
    formatted_est = now_est.strftime('%a, %b %d, %Y, %I:%M %p %Z')
    logger.info(f'GenAI for market outlook invoked at {formatted_ist}')

    if not is_enabled('genai'):
        logger.info("GenAI skipped for market outlook — disabled for this environment")
        return None

    try:
        client = genai.Client(api_key=secrets["gemini_api_key"])

        portfolio_text, underlyings = _get_portfolio_details()
        headlines = recent_headlines or []
        headlines_text = '\n'.join(f"- {h}" for h in headlines[:50]) or "(no recent headlines)"

        user_msg = (
            ramboq_config['genai_outlook_user_msg']
            .replace('{{PORTFOLIO_SYMBOLS}}', portfolio_text)
            .replace('{{MARKET_REPORT}}', market_content or "(no market report available)")
            .replace('{{RECENT_HEADLINES}}', headlines_text)
        )
        underlying_list = ', '.join(underlyings[:50]) if underlyings else 'none'
        user_msg += f"\n\nKey underlyings currently held (consider impact on these specifically): {underlying_list}"

        prompt = (
            f"Current date and time: {formatted_ist} IST | {formatted_est} EST\n\n"
            f"{user_msg}"
        )

        response = _generate_content(
            client,
            model=ramboq_config.get('genai_model', 'gemini-2.5-flash'),
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=ramboq_config['genai_outlook_system_msg'],
                tools=[types.Tool(google_search=types.GoogleSearch())],
                temperature=float(ramboq_config['genai_temperature']),
                max_output_tokens=int(ramboq_config['genai_max_tokens']),
                thinking_config=types.ThinkingConfig(
                    thinking_budget=get_int(
                        'genai.thinking_budget',
                        int(ramboq_config.get('genai_thinking_budget', 512))),
                ),
            ),
        )

        resp = response.text
        if not resp:
            logger.warning("Gemini returned empty response for market outlook")
            return None

        resp = _clean_genai_markdown(resp)

        logger.info(resp)
        return resp

    except Exception as e:
        from backend.shared.helpers.recovery import already_logged
        if not already_logged(e):
            logger.error(f"Gemini market outlook failed: {e}")
        return None


if __name__ == "__main__":
    print(get_market_update())
