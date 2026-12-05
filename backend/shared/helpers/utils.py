import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pyotp
import yaml
from babel.numbers import format_decimal

from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


# Repo root = backend/shared/helpers/utils.py → parent × 4
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_CONFIG_DIR = _REPO_ROOT / "backend" / "config"

# The two canonical server install roots. Checked by _branch_from_install_path()
# below. Deliberately plain (unresolved) Path objects — they're compared
# against the already-resolved _REPO_ROOT via Path.relative_to(), which does a
# pure path-component comparison, not a second symlink resolution.
_DEV_INSTALL_ROOT = Path("/opt/ramboq_dev")
_PROD_INSTALL_ROOT = Path("/opt/ramboq")


class CustomDict(dict):
    def __getitem__(self, key):
        # Check if any key in the dictionary ends with the specified key
        for k in self.keys():
            if k.endswith(key):
                return super().__getitem__(k)

        return None


# Load profile data from a YAML file
with open(_CONFIG_DIR / 'constants.yaml', 'r', errors='ignore', encoding='utf-8') as file:
    constants = yaml.safe_load(file)

# Load additional configuration data from a YAML file
with open(_CONFIG_DIR / 'frontend_config.yaml', 'r', encoding='utf-8', errors='ignore') as file:
    ramboq_config = yaml.safe_load(file)

# Load additional configuration data from a YAML file
with open(_CONFIG_DIR / 'secrets.yaml', 'r', encoding='utf-8', errors='ignore') as file:
    secrets = yaml.safe_load(file)  # Load YAML config file

# Load configuration from YAML file (merged deploy + connection settings)
with open(_CONFIG_DIR / 'backend_config.yaml', 'r', encoding='utf-8', errors='ignore') as file:
    config = yaml.safe_load(file)
    ramboq_deploy = config  # all deploy keys are now in backend_config.yaml

isd_codes = [f"{item['country']} ({item['code']})" for item in constants['isd_codes']]


# ---------------------------------------------------------------------------
# Deploy-branch resolution — second, independent signal (Sprint 1, D4)
# ---------------------------------------------------------------------------
#
# `deploy_branch` in backend_config.yaml is a committed YAML scalar that
# reads "main" in every commit. On the dev box it only reads "dev" because
# of an UNCOMMITTED server-side `sed` patch applied after each deploy
# (webhook/deploy.sh:188-191). If that patch is ever lost — a deploy.sh
# regression, a manual server edit, a restored-but-stale config — dev
# would silently believe it's prod: real DB, real broker connection.
#
# This section adds a second signal, derived from the real on-disk
# install path (or an explicit `RAMBOQ_BRANCH` env override), and fails
# closed — refuses to boot — the moment the two disagree on whether this
# process is prod. Local checkouts, CI and test sandboxes carry neither
# signal and are unaffected: they resolve from the YAML alone, exactly as
# before this change.


def _path_under(path: Path, root: Path) -> bool:
    """True when `path` is `root` itself or a descendant of it."""
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _branch_from_install_path() -> str | None:
    """
    Resolve the branch from the real on-disk install path. Checks the dev
    root FIRST — `/opt/ramboq_dev` is not a sub-path of `/opt/ramboq`, but
    this ordering guards against any future rename/prefix overlap anyway.

    Returns None (no signal) when the repo isn't checked out under either
    canonical root — a local dev checkout, CI runner, or test sandbox.

    Known residual: `_REPO_ROOT` is resolved via `Path(__file__).resolve()`,
    which follows symlinks. An install directory reached only through a
    symlink pointing somewhere other than the canonical root would resolve
    to that somewhere-else path and return None here (no signal, not a
    false positive) — flagged, not fixed, in this sprint.
    """
    if _path_under(_REPO_ROOT, _DEV_INSTALL_ROOT):
        return "dev"
    if _path_under(_REPO_ROOT, _PROD_INSTALL_ROOT):
        return "main"
    return None


def _branch_from_env() -> str | None:
    """
    Explicit operator override via `RAMBOQ_BRANCH` (expected "main" or
    "dev"). Nothing sets this today — in practice the install-path signal
    drives `resolve_deploy_branch()` — but it lets an operator override
    without a code change, and it takes priority over the install-path
    signal when both are present.
    """
    return os.environ.get("RAMBOQ_BRANCH") or None


def _compute_deploy_branch(yaml_value, signal):
    """
    Pure. Returns (resolved_branch, mismatch).

    No signal → trust the YAML value verbatim (today's exact behavior).
    Signal present and it agrees with the YAML on prod-ness ("main" vs.
    not-"main") → trust the YAML value verbatim (preserves the exact
    string, e.g. a non-"main" branch name like "workshop").
    Signal present and it disagrees with the YAML on prod-ness → a real,
    confirmed mismatch. Resolved falls back to the signal and
    mismatch=True, so the caller logs and refuses to boot (OD-3) rather
    than silently trusting the YAML alone.
    """
    if signal is None:
        return (yaml_value, False)
    yaml_is_main = (yaml_value == "main")
    signal_is_main = (signal == "main")
    if yaml_is_main != signal_is_main:
        return (signal, True)
    return (yaml_value, False)


def resolve_deploy_branch() -> str:
    """
    Resolve the branch this process is running as, combining the
    committed YAML scalar with the second, independent signal above.

    OD-3 (operator decision): on a confirmed disagreement this logs
    CRITICAL, prints to stderr (visible even before the async logger has
    flushed anything, which matters during early boot), and RAISES —
    the process refuses to boot rather than silently falling back to
    "dev" and continuing in a degraded-but-running state.
    """
    signal = _branch_from_env() or _branch_from_install_path()
    yaml_value = config.get("deploy_branch")
    resolved, mismatch = _compute_deploy_branch(yaml_value, signal)
    if mismatch:
        msg = f"[BRANCH-MISMATCH] yaml={yaml_value!r} signal={signal!r}"
        try:
            logger.critical(msg)
        except Exception:
            pass
        print(msg, file=sys.stderr)
        raise RuntimeError(
            f"[BRANCH-MISMATCH] refusing to boot: yaml={yaml_value!r} signal={signal!r}"
        )
    return resolved


# Computed once, at import time — never re-evaluated per call. Read it via
# resolved_deploy_branch() (a call-time accessor), never via
# `from ... import _RESOLVED_DEPLOY_BRANCH` (which would copy the value at
# import time and go stale under test monkeypatching).
_RESOLVED_DEPLOY_BRANCH = resolve_deploy_branch()


def resolved_deploy_branch() -> str:
    """
    Cheap, call-time read of the branch resolved once at import by
    `resolve_deploy_branch()`. This is the SSOT every branch-gating call
    site should read instead of re-deriving its own copy of
    `config.get("deploy_branch")`.
    """
    return _RESOLVED_DEPLOY_BRANCH


def is_prod_branch() -> bool:
    """
    True on the main (prod) branch, False on any dev branch. This is the
    hard outer gate for mode 2 vs mode 3 — on non-main every broker-
    hitting action writes mode='paper' regardless of any DB flag; on
    main the `execution.paper_trading_mode` master toggle decides.

    Reads the branch resolved once at import by `resolve_deploy_branch()`
    (env override, or the real on-disk install path, cross-checked against
    the committed YAML scalar) — not a live re-read of the YAML alone.
    """
    return resolved_deploy_branch() == "main"


def is_engine_idle() -> bool:
    """
    Should the running engine sit idle, skipping background tasks +
    broker calls? Returns True on non-main branches when
    `execution.dev_active` setting is False AND no sim/replay driver is
    running.

    Used by background tasks (_task_performance, _task_close,
    _task_sparkline_warm, _task_ticker_watchdog) and the KiteTicker
    auto-start gate to stop dev environments from hammering broker
    APIs when no operator is actively trading.

    Prod (main branch) always returns False so prod is unaffected —
    market data flows continuously as before.
    """
    if is_prod_branch():
        return False

    # Sim / replay drivers running mean the operator is actively
    # working — keep engine awake regardless of dev_active. Use lazy
    # imports to avoid a circular import at module load time.
    try:
        from backend.api.algo.sim.driver import get_driver as _sim_drv
        if _sim_drv().active:
            return False
    except Exception:
        pass
    try:
        from backend.api.algo.replay.driver import get_replay_driver as _replay_drv
        if _replay_drv().active:
            return False
    except Exception:
        pass

    # Read the dev_active setting. Missing / unparseable → False (idle).
    try:
        from backend.shared.helpers import settings as _settings
        return not _settings.get_bool("execution.dev_active", False)
    except Exception:
        return True   # safest default — stay idle if we can't read


def pytest_alert_transport_blocked() -> bool:
    """True when running under pytest and this call has not been
    explicitly opted in (via env var ``RAMBOQ_ALERT_TRANSPORT_OK``) to
    exercising the real leaf transport (Telegram / ntfy / SMTP).

    Production-safety guard: ``backend/tests/conftest.py`` sets
    ``PYTEST_RUNNING=1`` at import time but does NOT point the DB
    session at an isolated test database. ``is_enabled()`` above checks
    a DB setting (``notifications.<cap>_enabled``) before falling back
    to YAML branch defaults — so if a test run's process ever queries
    a real deployment's DB (e.g. a previous test populated
    ``backend.shared.helpers.settings._CACHE`` from a real DB), a
    disabled-by-YAML-default capability can read as enabled and this
    guard is the last line of defense against actually reaching
    Telegram / ntfy.sh / SMTP for real.

    Tests that deliberately exercise the real transport function (with
    the transport call itself mocked, e.g. ``requests.post`` or
    ``urllib.request.urlopen``) opt in via the ``alert_transport``
    pytest marker — see the autouse fixture in ``backend/tests/conftest.py``
    that sets ``RAMBOQ_ALERT_TRANSPORT_OK=1`` for marked tests only.
    """
    if not os.environ.get('PYTEST_RUNNING'):
        return False
    return os.environ.get('RAMBOQ_ALERT_TRANSPORT_OK') != '1'


def is_enabled(cap: str) -> bool:
    """
    Is capability `cap` (e.g., 'genai', 'telegram', 'mail', 'notify_on_deploy',
    'market_feed', 'simulator') enabled in this environment?

    Precedence:
      1. DB setting at `notifications.<cap>_enabled` (or
         `notifications.<cap>`) — lets the operator toggle live from
         /admin/settings without a redeploy.
      2. `cap_in_prod.<cap>` (on main) or `cap_in_dev.<cap>` (on any
         other branch) from backend_config.yaml. main defaults to True
         when the key is missing; dev defaults to False (opt-in).

    To turn a capability off live, flip its DB toggle; to persist
    across container rebuilds set it in the cap_in_* YAML block.
    """
    # DB override takes precedence for the caps that ship with a
    # matching DB toggle (telegram / email / notify_on_deploy etc).
    try:
        from backend.shared.helpers import settings as _settings
        db_raw = _settings._lookup_raw(f"notifications.{cap}_enabled")
        if db_raw is None:
            db_raw = _settings._lookup_raw(f"notifications.{cap}")
        if db_raw is not None:
            return str(db_raw).strip().lower() in ("1", "true", "yes", "on")
    except Exception:
        # Settings module not ready at import time; fall through to YAML.
        pass

    branch = config.get('deploy_branch')
    section = 'cap_in_prod' if branch == 'main' else 'cap_in_dev'
    caps = config.get(section) or {}
    default = branch == 'main'  # prod defaults on, dev defaults off
    if isinstance(caps, dict):
        return bool(caps.get(cap, default))
    # Legacy scalar cap_in_* True/False — treat as blanket gate
    return bool(caps)


def capitalize(text):
    """
    Capitalize text if it doesn't already contain uppercase characters.
    """
    return text if isinstance(text, (int, float)) or any([x.isupper() for x in text]) else text.title()


def generate_totp(totp_key):
    """Generate a valid TOTP using the secret key."""
    return pyotp.TOTP(totp_key).now()


def round_down_to_interval(dt: datetime, interval_minutes: int) -> datetime:
    total_minutes = dt.hour * 60 + dt.minute
    rounded_total_minutes = (total_minutes // interval_minutes) * interval_minutes

    rounded_hour = rounded_total_minutes // 60
    rounded_minute = rounded_total_minutes % 60

    return dt.replace(hour=rounded_hour % 24, minute=rounded_minute, second=0, microsecond=0)


def get_cycle_date(hours=8, mins=0):
    now = timestamp_indian()
    today_cutoff = now.replace(hour=hours, minute=mins, second=0, microsecond=0)

    if now >= today_cutoff:
        dt = now.date()
    else:
        dt = (now - timedelta(days=1)).date()
    return dt


def get_nearest_time(from_hour: int = 9, from_min: int = 0, to_hour: int = 23, to_min: int = 30,
                     interval: int = 10) -> str:
    now = timestamp_indian()
    from_time = now.replace(hour=from_hour, minute=from_min, second=0, microsecond=0)
    to_time = now.replace(hour=to_hour, minute=to_min, second=0, microsecond=0)

    # Handle time window crossing midnight

    in_window = from_time <= now <= to_time


    if in_window:
        rounded_time = round_down_to_interval(now, interval)
        return rounded_time.strftime("%d-%b-%y %H:%M")
    else:
        # Assume get_cycle_date returns a date object
        cycle_date = get_cycle_date(hours=9, mins=0)  # e.g., datetime.date(2025, 9, 7)

        # Combine with fixed time (23:30)
        fixed_datetime = datetime.combine(cycle_date, datetime.min.time()).replace(hour=23, minute=30)

        # Format as desired
        return fixed_datetime.strftime("%d-%b-%y %H:%M")


_MASK_RE = re.compile(r'\d')

# Account → masked-code registry, built from the live broker account
# list at Connections.rebuild_from_db time. Each account maps to:
#     <broker letter><1-based ordinal within broker>####
# Example registry with the operator's 5 accounts:
#     ZG0790 → Z1####    (1st Zerodha by alphabetical order)
#     ZJ6294 → Z2####
#     DH3747 → D1####    (1st Dhan)
#     DH6847 → D2####
#     GR87DF → G1####    (only Groww)
#
# Empty until `register_accounts` is called; mask_account falls back
# to scalar masking for unregistered codes so demo / test paths that
# never load Connections still produce a sensible mask.
_REGISTRY: dict[str, str] = {}


def register_accounts(accounts, client_ids: "dict[str, str] | None" = None) -> None:
    """Rebuild the mask registry from the current account list.

    Called from `Connections.rebuild_from_db()` whenever the broker
    list changes (initial load, operator adds/edits/removes a broker
    via /admin/brokers). Idempotent — re-registering replaces the
    previous mapping atomically.

    Mask shape: 6 chars total, last 4 masked.
      • When the natural first 2 chars are UNIQUE across the account
        list, preserve them as-is:
            ZG0790 → ZG####     (only Zerodha-G account)
            ZJ6294 → ZJ####     (only Zerodha-J account)
            GR87DF → GR####     (only Groww account)
      • When 2+ accounts collide on their first 2 chars (e.g. both
        Dhan accounts start with 'DH'), fall back to the
        ordinal-disambiguator:
            DH3747 → D1####     (1st Dhan by alphabetical order)
            DH6847 → D2####     (2nd Dhan)

    Sort order is the raw account code so ordinal assignment stays
    deterministic across deploys: if you add a new Dhan account
    whose code sorts after the existing two, it becomes D3#### and
    the existing D1 / D2 don't renumber.

    Operator: 'for the masked accounts, only the last 4 chars should
    be masked. for dhan the first 2 chars should show as D1 and D2'.

    ``client_ids`` (2026-10-24) — optional {account_code: raw_client_id}
    mapping (e.g. Dhan's numeric `client_id`, distinct from the internal
    account code). For every account that has one, the registry gets an
    ALIAS entry reusing that account's own already-computed mask —
    `_REGISTRY[client_id] = _REGISTRY[account_code]` — rather than
    deriving an independent mask from the client_id's own characters.
    Deriving independently would collide for the real Dhan pair too:
    both real Dhan client_ids are the same length and share the same
    first 2 characters. Aliasing means any log line showing e.g.
    `D1####` unambiguously means the same real account whether it came
    from the internal code or the raw numeric id.

    A falsy/blank client_id is skipped. An alias is only ever added for
    an account that made it into `new_map` above, and never overwrites
    an existing key (defends against the near-impossible case of a
    client_id string colliding with a real account code).
    """
    global _REGISTRY
    # First pass: bucket by FIRST-2-CHAR prefix to detect collisions.
    by_prefix2: dict[str, list[str]] = {}
    for a in sorted(set(accounts or []) - {"", "TOTAL"}):
        if not a or len(a) < 2:
            continue
        by_prefix2.setdefault(a[:2].upper(), []).append(a)

    new_map: dict[str, str] = {}
    for prefix2, accts in by_prefix2.items():
        if len(accts) == 1:
            # No collision — keep the natural first 2 chars.
            new_map[accts[0]] = f"{prefix2}####"
        else:
            # Collision — use broker-letter + 1-based ordinal so
            # multi-account brokers like the operator's two Dhans
            # stay distinguishable in masked views.
            broker_letter = prefix2[0]
            for i, a in enumerate(accts, 1):
                new_map[a] = f"{broker_letter}{i}####"

    for acct, cid in (client_ids or {}).items():
        if not cid or acct not in new_map:
            continue
        cid = str(cid).strip()
        if not cid or cid in new_map:
            continue
        new_map[cid] = new_map[acct]

    _REGISTRY = new_map


def _scalar_mask(s: str) -> str:
    """Fallback for accounts not in the registry: replace ALL digits
    with `#` (the old default). Letters preserved. Examples:
        'ZG0790' → 'ZG####'
        'GR87DF' → 'GR##DF'
    Used when register_accounts hasn't run yet (e.g. ad-hoc scripts,
    tests, or transient calls during boot before Connections loads).
    """
    return _MASK_RE.sub('#', s)


def mask_account(s: str) -> str:
    """Scalar account-mask. Examples (after register_accounts has run):
        'ZG0790' → 'Z1####'
        'ZJ6294' → 'Z2####'
        'DH3747' → 'D1####'
        'DH6847' → 'D2####'
        'GR87DF' → 'G1####'

    The mask shape is <broker letter><1-based ordinal>#### — operator
    asked for this so the broker is recognisable at a glance AND
    multiple accounts at the same broker don't collapse to the same
    masked string.

    TOTAL is special-cased — it's a virtual aggregate row, not a real
    account, and should pass through unchanged in every masked view."""
    if not s:
        return ""
    if s == "TOTAL":
        return s
    if s in _REGISTRY:
        return _REGISTRY[s]
    return _scalar_mask(s)


def is_account_registered(account: str) -> bool:
    """True iff `account` currently has its own entry in the live mask
    registry (i.e. `register_accounts()` processed it as part of the
    real, current broker-account roster).

    A REGISTERED account's mask is guaranteed unique across every
    OTHER registered account — that is the entire point of
    `register_accounts()`'s ordinal-disambiguation algorithm (`D1####`
    vs `D2####` etc). An UNREGISTERED account falls back to
    `_scalar_mask()`, which has no such guarantee: it can
    coincidentally collide with ANY other unregistered account's mask
    (e.g. both `ZZ0001` and `ZZ0002` scalar-mask to `ZZ####`).

    Callers that need to know whether `mask_account(account)` is safe
    to use as a UNIQUE lookup key — e.g. filtering a table that only
    ever stores the masked form, never the raw account, such as
    `BrokerPnlHistory.account` — should check this FIRST and fail safe
    (skip attribution, never guess) when it's False."""
    return bool(account) and account in _REGISTRY


def unmask_account(masked: str) -> str:
    """Reverse of `mask_account()` — resolves an already-masked string
    (e.g. 'Z1####') back to the real account code (e.g. 'ZG0790') via
    the live `_REGISTRY`.

    Exists for a privileged (admin/designated) caller reading a data
    source whose own records are masked AT WRITE TIME — e.g.
    `BrokerPnlHistory.account`, which stores only the masked form
    because a raw code must never reach that table (see its own model
    docstring). Without this, an admin would see unmasked codes on
    every OTHER grid but masked codes on that one, purely as an
    artifact of where the masking happened, not because they're any
    less entitled to the real value.

    O(n) over the registry per call (n is the account count, typically
    single digits) — cheap, and simpler than maintaining a second,
    separately-invalidated reverse map in lockstep with `register_accounts()`.

    Returns the input UNCHANGED when it doesn't match any currently
    registered masked form — 'TOTAL', an empty string, a value that
    was never masked, or an account that existed in the data but has
    since been removed from the live registry. Never raises, never
    guesses: an unresolvable value degrades to "still masked", not to
    a wrong real account."""
    if not masked or masked == "TOTAL":
        return masked
    for real, m in _REGISTRY.items():
        if m == masked:
            return real
    return masked


def remap_account_keyed_dict(d: dict, translate) -> dict:
    """Rebuild `d` with every key passed through `translate` — the
    account itself when the key is a bare account string, or just the
    FIRST element when the key is a tuple (e.g. `(account, month)`,
    as `get_pnl_by_account_month()`'s `cells` dict uses). `translate`
    is typically `mask_account` or `unmask_account`.

    Shared by any endpoint whose result dict is keyed by account (or
    by an account-led tuple) — e.g. `account_totals`, `cells` — so a
    translation never needs its own hand-rolled loop per caller."""
    out = {}
    for k, v in d.items():
        k = (translate(k[0]), *k[1:]) if isinstance(k, tuple) else translate(k)
        out[k] = v
    return out


def remap_account_field_rows(rows: list, translate, field: str = "account") -> list:
    """Rewrite `field` (default `'account'`) on every dict in `rows`
    through `translate` — IN PLACE, and also returned for chaining.
    `translate` is typically `mask_account` or `unmask_account`.

    Shared by any endpoint whose result is a list of per-row dicts
    carrying an account field — e.g. `segment_cells`, a tradebook row
    — so a translation never needs its own hand-rolled loop per caller."""
    for row in rows:
        row[field] = translate(row[field])
    return rows


def mask_column(col):
    return col.astype(str).map(mask_account)


# Pattern matching the broker-account-code shape used by Zerodha (ZG####,
# ZJ####), Dhan (DH####), and Groww (GR####) — two uppercase letters
# followed by 4-8 alphanumerics. Used by `mask_account_in_text` to
# rewrite account codes embedded inside free-form payload strings.
_ACCT_IN_TEXT_RE = re.compile(r'\b([A-Z]{2}[A-Z0-9]{4,8})\b')


def mask_account_in_text(text: str | None) -> str | None:
    """Mask every broker-account code embedded inside a free-form text
    blob (typically a JSON payload string). Each match is rewritten via
    the canonical `mask_account()` registry so ordinal-aware codes
    (DH3747 → D1####, DH6847 → D2####) survive the substitution.

    Returns the input unchanged when None, empty, or no account-shaped
    tokens are present. Used by /orders/events surfaces to scrub
    payload_json for non-admin viewers."""
    if not text:
        return text
    return _ACCT_IN_TEXT_RE.sub(lambda m: mask_account(m.group(1)), text)


def add_comma_to_number(x):
    if pd.isna(x):
        return ""
    try:
        num = float(x)
        if abs(num) >= 1000:
            # No decimals for numbers >= 1000
            return format_decimal(num, locale="en_IN", format="#,##,##0")
        else:
            # Max 2 decimal places
            return format_decimal(num, locale="en_IN", format="#,##0.##")
    except Exception:
        return x


def validate_email(email: str) -> bool:
    """Check if email has a valid format."""
    pattern = r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$"
    return re.match(pattern, email) is not None


def validate_password_standard(password: str) -> tuple[bool, str]:
    """
    Validate password if not in production.
    Returns:
        (bool, str): (is_valid, message)
    """
    # Read live: `auth.enforce_password_standard` in /admin/settings;
    # YAML `enforce_password_standard` is the boot-time fallback.
    from backend.shared.helpers.settings import get_bool
    if not get_bool("auth.enforce_password_standard",
                    bool(ramboq_deploy.get('enforce_password_standard', False))):
        return True, "Validation skipped in production mode."

    if len(password) < 8:
        return False, "Password must be at least 8 characters long."
    if not re.search(r"[A-Z]", password):
        return False, "Password must contain at least one uppercase letter."
    if not re.search(r"[a-z]", password):
        return False, "Password must contain at least one lowercase letter."
    if not re.search(r"[0-9]", password):
        return False, "Password must contain at least one digit."
    if not re.search(r"[!@#$%^&*(),.?\":{}|<>]", password):
        return False, "Password must contain at least one special character."

    return True, "Password is valid."

