import { describe, it, expect } from 'vitest';
import { expiryPnl, expiryPnlWithRealised, AVG_PRICE_IS_COST_BASIS, legExtrinsicDisplay, positionExpPnl, positionExpPnlPieces, buildPositionRowFromBroker, splitClosedReopened } from '../../data/expiryPnl.js';
import { baseDayPnlForPosition, isBaselineGap } from '../../data/nav.js';

describe('expiryPnl', () => {
  const spot = 100;

  // ============================================================================
  // Call option tests
  // ============================================================================

  describe('call option (CE)', () => {
    it('uses qty when provided (long call)', () => {
      const c = { symbol: 'NIFTY100CE', qty: 1, avg_cost: 5, kind: 'opt' };
      // intrinsic at spot=100: max(0, 100-100) = 0
      // pnl: (0 - 5) * 1 = -5
      expect(expiryPnl(c, spot)).toBe(-5);
    });

    it('uses quantity as fallback when qty is missing (long call)', () => {
      const c = { symbol: 'NIFTY100CE', quantity: 1, avg_cost: 5, kind: 'opt' };
      // intrinsic at spot=100: max(0, 100-100) = 0
      // pnl: (0 - 5) * 1 = -5
      expect(expiryPnl(c, spot)).toBe(-5);
    });

    it('uses avg_cost when provided (long call)', () => {
      const c = { symbol: 'NIFTY100CE', qty: 1, avg_cost: 5, kind: 'opt' };
      // intrinsic: max(0, 100-100) = 0
      // pnl: (0 - 5) * 1 = -5
      expect(expiryPnl(c, spot)).toBe(-5);
    });

    it('uses average_price as fallback when avg_cost is missing (long call)', () => {
      const c = { symbol: 'NIFTY100CE', qty: 1, average_price: 5, kind: 'opt' };
      // intrinsic: max(0, 100-100) = 0
      // pnl: (0 - 5) * 1 = -5
      expect(expiryPnl(c, spot)).toBe(-5);
    });

    it('falls back to both quantity and average_price (API field names)', () => {
      const c = { symbol: 'NIFTY100CE', quantity: 2, average_price: 3, kind: 'opt' };
      // intrinsic at spot=100: max(0, 100-100) = 0
      // pnl: (0 - 3) * 2 = -6
      expect(expiryPnl(c, spot)).toBe(-6);
    });

    it('handles short call (negative qty)', () => {
      const c = { symbol: 'NIFTY100CE', qty: -1, avg_cost: 5, kind: 'opt' };
      // intrinsic: max(0, 100-100) = 0
      // pnl: (0 - 5) * (-1) = 5 (profit on short)
      expect(expiryPnl(c, spot)).toBe(5);
    });

    it('handles short call with quantity fallback', () => {
      const c = { symbol: 'NIFTY100CE', quantity: -1, average_price: 5, kind: 'opt' };
      // intrinsic: max(0, 100-100) = 0
      // pnl: (0 - 5) * (-1) = 5
      expect(expiryPnl(c, spot)).toBe(5);
    });

    it('handles ITM call with positive profit', () => {
      const c = { symbol: 'NIFTY90CE', quantity: 2, average_price: 3, kind: 'opt' };
      // intrinsic at spot=100: max(0, 100-90) = 10
      // pnl: (10 - 3) * 2 = 14
      expect(expiryPnl(c, spot)).toBe(14);
    });

    it('uses legAnalyticsBySymbol to override strike parsing', () => {
      const c = { symbol: 'NIFTY100CE', qty: 1, avg_cost: 5, kind: 'opt' };
      const legAnalytics = { 'NIFTY100CE': { strike: 95, opt_type: 'CE' } };
      // intrinsic at spot=100, strike=95: max(0, 100-95) = 5
      // pnl: (5 - 5) * 1 = 0
      expect(expiryPnl(c, spot, legAnalytics)).toBe(0);
    });
  });

  // ============================================================================
  // Put option tests
  // ============================================================================

  describe('put option (PE)', () => {
    it('uses qty when provided (long put)', () => {
      const c = { symbol: 'NIFTY100PE', qty: 1, avg_cost: 5, kind: 'opt' };
      // intrinsic at spot=100: max(0, 100-100) = 0
      // pnl: (0 - 5) * 1 = -5
      expect(expiryPnl(c, spot)).toBe(-5);
    });

    it('uses quantity as fallback when qty is missing (long put)', () => {
      const c = { symbol: 'NIFTY100PE', quantity: 1, avg_cost: 5, kind: 'opt' };
      // intrinsic: max(0, 100-100) = 0
      // pnl: (0 - 5) * 1 = -5
      expect(expiryPnl(c, spot)).toBe(-5);
    });

    it('uses average_price as fallback when avg_cost is missing (long put)', () => {
      const c = { symbol: 'NIFTY100PE', qty: 1, average_price: 5, kind: 'opt' };
      // intrinsic: max(0, 100-100) = 0
      // pnl: (0 - 5) * 1 = -5
      expect(expiryPnl(c, spot)).toBe(-5);
    });

    it('falls back to both quantity and average_price (API field names)', () => {
      const c = { symbol: 'NIFTY100PE', quantity: 2, average_price: 3, kind: 'opt' };
      // intrinsic: max(0, 100-100) = 0
      // pnl: (0 - 3) * 2 = -6
      expect(expiryPnl(c, spot)).toBe(-6);
    });

    it('handles ITM put with positive profit', () => {
      const c = { symbol: 'NIFTY110PE', quantity: 2, average_price: 3, kind: 'opt' };
      // intrinsic at spot=100: max(0, 110-100) = 10
      // pnl: (10 - 3) * 2 = 14
      expect(expiryPnl(c, spot)).toBe(14);
    });

    it('handles short put (negative qty)', () => {
      const c = { symbol: 'NIFTY100PE', quantity: -1, average_price: 5, kind: 'opt' };
      // intrinsic: max(0, 100-100) = 0
      // pnl: (0 - 5) * (-1) = 5 (profit on short)
      expect(expiryPnl(c, spot)).toBe(5);
    });
  });

  // ============================================================================
  // Futures tests
  // ============================================================================

  describe('futures (fut)', () => {
    it('uses qty when provided', () => {
      const c = { symbol: 'NIFTY', qty: 1, avg_cost: 95, kind: 'fut' };
      // pnl: (spot - avg_cost) * qty = (100 - 95) * 1 = 5
      expect(expiryPnl(c, spot)).toBe(5);
    });

    it('uses quantity as fallback when qty is missing', () => {
      const c = { symbol: 'NIFTY', quantity: 1, avg_cost: 95, kind: 'fut' };
      // pnl: (100 - 95) * 1 = 5
      expect(expiryPnl(c, spot)).toBe(5);
    });

    it('uses average_price as fallback when avg_cost is missing', () => {
      const c = { symbol: 'NIFTY', qty: 1, average_price: 95, kind: 'fut' };
      // pnl: (100 - 95) * 1 = 5
      expect(expiryPnl(c, spot)).toBe(5);
    });

    it('falls back to both quantity and average_price (API field names)', () => {
      const c = { symbol: 'NIFTY', quantity: 2, average_price: 95, kind: 'fut' };
      // pnl: (100 - 95) * 2 = 10
      expect(expiryPnl(c, spot)).toBe(10);
    });

    it('handles short future (negative qty)', () => {
      const c = { symbol: 'NIFTY', quantity: -1, average_price: 105, kind: 'fut' };
      // pnl: (100 - 105) * (-1) = 5 (profit on short)
      expect(expiryPnl(c, spot)).toBe(5);
    });
  });

  // ============================================================================
  // Equity tests
  // ============================================================================

  describe('equity (eq)', () => {
    it('uses qty when provided', () => {
      const c = { symbol: 'TCS', qty: 10, avg_cost: 95, kind: 'eq' };
      // pnl: (100 - 95) * 10 = 50
      expect(expiryPnl(c, spot)).toBe(50);
    });

    it('uses quantity as fallback when qty is missing', () => {
      const c = { symbol: 'TCS', quantity: 10, avg_cost: 95, kind: 'eq' };
      // pnl: (100 - 95) * 10 = 50
      expect(expiryPnl(c, spot)).toBe(50);
    });

    it('falls back to both quantity and average_price (API field names)', () => {
      const c = { symbol: 'TCS', quantity: 10, average_price: 95, kind: 'eq' };
      // pnl: (100 - 95) * 10 = 50
      expect(expiryPnl(c, spot)).toBe(50);
    });
  });

  // ============================================================================
  // Edge cases
  // ============================================================================

  describe('edge cases', () => {
    it('returns null when spot is missing', () => {
      const c = { symbol: 'NIFTY100CE', qty: 1, avg_cost: 5, kind: 'opt' };
      expect(expiryPnl(c, null)).toBe(null);
      expect(expiryPnl(c, undefined)).toBe(null);
    });

    it('returns null when spot is non-positive', () => {
      const c = { symbol: 'NIFTY100CE', qty: 1, avg_cost: 5, kind: 'opt' };
      expect(expiryPnl(c, 0)).toBe(null);
      expect(expiryPnl(c, -10)).toBe(null);
    });

    it('returns null when qty is 0', () => {
      const c = { symbol: 'NIFTY100CE', qty: 0, avg_cost: 5, kind: 'opt' };
      expect(expiryPnl(c, spot)).toBe(null);
    });

    it('returns null when both qty and quantity are missing (fallback to 0)', () => {
      const c = { symbol: 'NIFTY100CE', avg_cost: 5, kind: 'opt' };
      expect(expiryPnl(c, spot)).toBe(null);
    });

    it('treats avg_cost=0 as valid (fresh intraday fills)', () => {
      const c = { symbol: 'NIFTY100CE', qty: 1, avg_cost: 0, kind: 'opt' };
      // intrinsic: max(0, 100-100) = 0
      // pnl: (0 - 0) * 1 = 0 (still returns 0, not null)
      expect(expiryPnl(c, spot)).toBe(0);
    });

    it('treats average_price=0 as valid (fallback)', () => {
      const c = { symbol: 'NIFTY100CE', qty: 1, average_price: 0, kind: 'opt' };
      // intrinsic: max(0, 100-100) = 0
      // pnl: (0 - 0) * 1 = 0
      expect(expiryPnl(c, spot)).toBe(0);
    });

    it('returns null when option strike cannot be parsed and legAnalytics missing', () => {
      const c = { symbol: 'BADOPTION', qty: 1, avg_cost: 5, kind: 'opt' };
      expect(expiryPnl(c, spot)).toBe(null);
    });

    it('returns null when option opt_type cannot be parsed and legAnalytics missing', () => {
      const c = { symbol: 'NIFTY100XX', qty: 1, avg_cost: 5, kind: 'opt' };
      expect(expiryPnl(c, spot)).toBe(null);
    });

    it('prefers legAnalytics strike over regex parse', () => {
      const c = { symbol: 'NIFTY100CE', qty: 1, avg_cost: 5, kind: 'opt' };
      const legAnalytics = { 'NIFTY100CE': { strike: 98, opt_type: 'CE' } };
      // intrinsic at spot=100, strike=98: max(0, 100-98) = 2
      // pnl: (2 - 5) * 1 = -3
      expect(expiryPnl(c, spot, legAnalytics)).toBe(-3);
    });
  });

  // ============================================================================
  // Field precedence tests
  // ============================================================================

  describe('field precedence (qty over quantity, avg_cost over average_price)', () => {
    it('prefers qty over quantity', () => {
      const c = { symbol: 'NIFTY', qty: 5, quantity: 999, avg_cost: 95, kind: 'fut' };
      // pnl should use qty=5: (100 - 95) * 5 = 25
      expect(expiryPnl(c, spot)).toBe(25);
    });

    it('prefers avg_cost over average_price', () => {
      const c = { symbol: 'NIFTY', qty: 1, avg_cost: 95, average_price: 999, kind: 'fut' };
      // pnl should use avg_cost=95: (100 - 95) * 1 = 5
      expect(expiryPnl(c, spot)).toBe(5);
    });

    it('uses quantity when qty is undefined and average_price when avg_cost is undefined', () => {
      const c = { symbol: 'NIFTY', quantity: 3, average_price: 97, kind: 'fut' };
      // pnl: (100 - 97) * 3 = 9
      expect(expiryPnl(c, spot)).toBe(9);
    });
  });

  // ============================================================================
  // Numeric coercion tests
  // ============================================================================

  describe('numeric coercion', () => {
    it('coerces string qty to number', () => {
      const c = { symbol: 'NIFTY', qty: '2', avg_cost: '95', kind: 'fut' };
      // pnl: (100 - 95) * 2 = 10
      expect(expiryPnl(c, spot)).toBe(10);
    });

    it('coerces string quantity to number (fallback)', () => {
      const c = { symbol: 'NIFTY', quantity: '2', average_price: '95', kind: 'fut' };
      // pnl: (100 - 95) * 2 = 10
      expect(expiryPnl(c, spot)).toBe(10);
    });

    it('coerces string spot to number', () => {
      const c = { symbol: 'NIFTY', qty: 1, avg_cost: 95, kind: 'fut' };
      // pnl: (100 - 95) * 1 = 5
      expect(expiryPnl(c, Number('100'))).toBe(5);
    });
  });

  // ============================================================================
  // Weekly-symbol strike parsing (decomposeSymbol-based — regression guard
  // against the broken inline regex that greedily captured the whole
  // numeric run as strike for symbols like NIFTY2592324000CE)
  // ============================================================================

  describe('weekly-symbol strike parsing (via decomposeSymbol)', () => {
    it('parses NIFTY weekly single-digit-month symbol (Sep, day 23, strike 24000)', () => {
      const c = { symbol: 'NIFTY2592324000CE', qty: 1, avg_cost: 100, kind: 'opt' };
      // strike=24000, spot=24500 → intrinsic = max(0, 24500-24000) = 500
      // pnl: (500 - 100) * 1 = 400
      expect(expiryPnl(c, 24500)).toBe(400);
    });

    it('parses October weekly symbol (monCode "O")', () => {
      const c = { symbol: 'NIFTY25O0724500PE', qty: 2, avg_cost: 50, kind: 'opt' };
      // strike=24500, spot=24000 → intrinsic (PE) = max(0, 24500-24000) = 500
      // pnl: (500 - 50) * 2 = 900
      expect(expiryPnl(c, 24000)).toBe(900);
    });

    it('parses monthly NIFTY symbol (unaffected by the weekly-parse fix)', () => {
      const c = { symbol: 'NIFTY25SEP24000CE', qty: 1, avg_cost: 100, kind: 'opt' };
      expect(expiryPnl(c, 24500)).toBe(400);
    });

    it('parses MCX monthly commodity option (CRUDEOIL)', () => {
      const c = { symbol: 'CRUDEOIL25OCT5800CE', qty: 1, avg_cost: 50, kind: 'opt' };
      // strike=5800, spot=5900 → intrinsic = 100; pnl = (100-50)*1 = 50
      expect(expiryPnl(c, 5900)).toBe(50);
    });

    it('parses BFO weekly symbol (SENSEX)', () => {
      const c = { symbol: 'SENSEX2591281000CE', qty: 1, avg_cost: 200, kind: 'opt' };
      // strike=81000, spot=81500 → intrinsic = 500; pnl = (500-200)*1 = 300
      expect(expiryPnl(c, 81500)).toBe(300);
    });

    // Regression guard (2026-09): the bare-suffix regex fallback must only
    // fire for symbols that carry no Kite year/month encoding at all.
    // Monthly-shaped symbols on a digit/punctuation-bearing root (M&M,
    // BAJAJ-AUTO) parse unambiguously via the monthly-tail capture, since
    // the 3-letter month always separates year from strike. Weekly-shaped
    // symbols on a digit-bearing root are genuinely ambiguous (no letter
    // separator) — those must return null rather than have the day-code
    // and strike silently merged into one garbage number by the old
    // unconditional fallback.
    describe('bare-suffix fallback gating', () => {
      it('still parses plain strike-only synthetic symbols (no year/month encoding) via the bare fallback', () => {
        // "23100" is a realistic 5-digit NIFTY strike with NO year+month
        // prefix — must NOT be mistaken for Kite-shaped and must still
        // resolve via the bare-suffix fallback (regression: an earlier,
        // looser gate falsely flagged this as Kite-shaped and returned
        // null instead of parsing strike=23100).
        const c = { symbol: 'NIFTY23100CE', qty: 25, avg_cost: 50, kind: 'opt' };
        // intrinsic = max(0, 23200-23100) = 100; pnl = (100-50)*25 = 1250
        expect(expiryPnl(c, 23200)).toBe(1250);
      });

      it('parses a monthly symbol on a punctuation-bearing root (M&M) via the monthly-tail capture, even though decomposeSymbol rejects it', () => {
        // decomposeSymbol's root pattern is pure-letters-only ([A-Z]+?) and
        // cannot match a "&" — the whole regex fails to match. But the
        // 3-letter month code ("APR") unambiguously separates the year from
        // the strike regardless of what precedes it, so this is safe to
        // parse directly from the monthly-tail capture group — M&M is a
        // real, heavily-traded F&O stock and must not go blank.
        const c = { symbol: 'M&M25APR2800CE', qty: 1, avg_cost: 5, kind: 'opt' };
        // strike=2800, spot=2850 → intrinsic = 50; pnl = (50-5)*1 = 45
        expect(expiryPnl(c, 2850)).toBe(45);
      });

      it('parses a monthly symbol on a hyphenated root (BAJAJ-AUTO) via the monthly-tail capture, even though decomposeSymbol rejects it', () => {
        const c = { symbol: 'BAJAJ-AUTO25APR8000CE', qty: 1, avg_cost: 5, kind: 'opt' };
        // strike=8000, spot=8100 → intrinsic = 100; pnl = (100-5)*1 = 95
        expect(expiryPnl(c, 8100)).toBe(95);
      });

      it('returns null for a weekly-shaped symbol on a digit-bearing root (NIFTYNXT50) — decomposeSymbol mis-splits it, not just rejects it', () => {
        // NIFTYNXT50 is a real root containing digits. decomposeSymbol's
        // weekly regex has no way to know where the root ends, so it does
        // NOT fail outright — it "succeeds" with a garbage split: root=
        // "NIFTYNXT", yy="50", monthCode="2", dd="56" (day 56 is
        // impossible), strike="24400" — instead of the true root=
        // "NIFTYNXT50", yy="25", monthCode="6", dd="24", strike="400".
        // The invalid day must be caught and the symbol treated as
        // unparseable (weekly has no letter separator, so — unlike the
        // monthly case above — there is no safe way to recover the real
        // strike from the tail alone).
        const c = { symbol: 'NIFTYNXT5025624400CE', qty: 1, avg_cost: 5, kind: 'opt' };
        expect(expiryPnl(c, 100)).toBe(null);
      });
    });
  });
});

// ============================================================================
// expiryPnlWithRealised — unified partial-close / realised-inclusive helper
// ============================================================================

describe('expiryPnlWithRealised', () => {
  it('AVG_PRICE_IS_COST_BASIS defaults to true (flagged-decision default)', () => {
    expect(AVG_PRICE_IS_COST_BASIS).toBe(true);
  });

  it('open F&O position: adds realised to the intrinsic-value expiry P&L', () => {
    const c = { symbol: 'NIFTY100CE', qty: 1, avg_cost: 5, kind: 'opt', realised: 20 };
    // ev = (0 - 5) * 1 = -5; + realised(20) = 15
    expect(expiryPnlWithRealised(c, 100)).toBe(15);
  });

  it('fully closed today (qty=0): returns realised directly, no spot needed', () => {
    const c = { symbol: 'NIFTY100CE', qty: 0, kind: 'opt', realised: 750 };
    expect(expiryPnlWithRealised(c, null)).toBe(750);
  });

  it('fully closed today with realised=0 AND no pnl field: returns 0, not null (realised was explicitly supplied)', () => {
    const c = { symbol: 'NIFTY100CE', qty: 0, kind: 'opt', realised: 0 };
    expect(expiryPnlWithRealised(c, null)).toBe(0);
  });

  it('fully closed today with realised=0 alongside a real pnl: falls back to pnl, not 0 (both-zero-fields-fall-back-to-pnl convention — matches nav.js:currentTotalProfit exactly). Kite is documented to ship realised=0 on settlement alongside the true P&L in pnl; trusting a present-but-zero realised used to silently drop it — the audited root cause of the NavStrip/Snapshot Exp P&L divergence.', () => {
    const c = { symbol: 'NIFTY100CE', qty: 0, kind: 'opt', realised: 0, pnl: 750 };
    expect(expiryPnlWithRealised(c, null)).toBe(750);
  });

  it('fully closed today with no realised field at all: returns null (unusable row)', () => {
    const c = { symbol: 'NIFTY100CE', qty: 0, kind: 'opt' };
    expect(expiryPnlWithRealised(c, null)).toBe(null);
  });

  it('partial close (Groww-style overnight_quantity=0, remaining qty + realised carried): unified with ev', () => {
    // Groww hardcodes overnight_quantity=0 — this exercises the same shared
    // function the Legs page's splitClosedReopened-derived rows now use.
    const c = { symbol: 'NIFTY', qty: 5, avg_cost: 95, kind: 'fut', realised: 100, overnight_quantity: 0 };
    // ev = (100-95)*5 = 25; + realised(100) = 125
    expect(expiryPnlWithRealised(c, 100)).toBe(125);
  });

  it('MCX futures: falls back to expiryPnl (S − cost) × qty, unaffected by option strike parsing', () => {
    const c = { symbol: 'CRUDEOIL25OCTFUT', qty: 2, avg_cost: 5800, kind: 'fut', realised: 0 };
    expect(expiryPnlWithRealised(c, 5900)).toBe(200);
  });

  it('no spot / unparseable option and qty != 0: returns null', () => {
    const c = { symbol: 'BADOPTION', qty: 1, avg_cost: 5, kind: 'opt', realised: 10 };
    expect(expiryPnlWithRealised(c, 100)).toBe(null);
  });
});

// ============================================================================
// positionExpPnl — NavStrip/Snapshot SSOT fix (2026-09). Store-side split-
// aware realised derivation: runs a RAW broker position row through the
// SAME splitClosedReopened the derivatives Snapshot grid uses before
// valuing it, instead of trusting the broker's raw (documented-unreliable)
// `realised` field directly.
//
// Worked example from the audit (docs/specs/PULSE_SPEC.md:1343 documents
// Kite shipping `realised: 0` alongside a real settlement pnl): overnight
// short 150 NIFTY CE @200, 75 bought back today @150 (realising 3,750),
// OTM at expiry (0 intrinsic on the remaining 75-short). This is the exact
// scenario that used to make NavStrip's Exp P&L total diverge from the
// derivatives Snapshot grid's TOTAL.
// ============================================================================

describe('positionExpPnl — split-aware realised derivation (NavStrip/Snapshot SSOT regression)', () => {
  const rawRow = {
    tradingsymbol: 'NIFTY24000CE',
    account: 'ACC1',
    quantity: -75,           // remaining (post-buyback) short qty
    average_price: 200,      // original entry cost (unaffected by the partial close)
    last_price: 10,
    prev_close: 200,
    overnight_quantity: -150,
    day_buy_quantity: 75,
    day_sell_quantity: 0,
    day_buy_value: 11250,    // 75 @ 150
    day_sell_value: 0,
    pnl: 3750,
    realised: 0,             // Kite ships this — the documented-unreliable field
  };
  const spot = 23000; // OTM — intrinsic 0 at strike 24000

  it('sums the closed + open pieces: 3,750 realised (closed) + 15,000 unrealised (open) = 18,750 — matches Snapshot', () => {
    expect(positionExpPnl(rawRow, 'opt', spot)).toBe(18750);
  });

  it('the OLD unsplit computation (pre-fix NavStrip behavior) undercounts by exactly the closed realised leg: 15,000, not 18,750', () => {
    const unsplitRow = {
      symbol: rawRow.tradingsymbol, qty: rawRow.quantity, avg_cost: rawRow.average_price,
      kind: 'opt', realised: rawRow.realised, pnl: rawRow.pnl,
    };
    expect(expiryPnlWithRealised(unsplitRow, spot)).toBe(15000);
    expect(expiryPnlWithRealised(unsplitRow, spot)).not.toBe(positionExpPnl(rawRow, 'opt', spot));
  });

  it('returns null (not a partial sum) when a still-open split piece has no anchor yet — matches the prior `anchor > 0` gate', () => {
    expect(positionExpPnl(rawRow, 'opt', null)).toBe(null);
    expect(positionExpPnl(rawRow, 'opt', 0)).toBe(null);
  });

  it('a row with no today activity (no split) still returns the plain intrinsic + realised value', () => {
    const flatRow = { tradingsymbol: 'NIFTY24000CE', quantity: -75, average_price: 200, realised: 500, pnl: 3000 };
    // no split (dbq=dsq=0) → ev = (0-200)*(-75) = 15000; + realised(500) = 15500
    expect(positionExpPnl(flatRow, 'opt', spot)).toBe(15500);
  });

  it('non-FO kind returns null', () => {
    expect(positionExpPnl(rawRow, /** @type {any} */ ('eq'), spot)).toBe(null);
  });
});

// ============================================================================
// positionExpPnlPieces — per-piece variant (2026-09, Commit 5). Returns the
// array of per-piece values IN splitClosedReopened ORDER, instead of the
// pre-summed total, so a page-level consumer that splits the SAME raw row
// via the SAME pure function can zip its own display rows against these
// values index-for-index (not by account+symbol, which can collide across
// product types).
// ============================================================================

describe('positionExpPnlPieces', () => {
  const rawRow = {
    tradingsymbol: 'NIFTY24000CE',
    account: 'ACC1',
    quantity: -75,
    average_price: 200,
    last_price: 10,
    prev_close: 200,
    overnight_quantity: -150,
    day_buy_quantity: 75,
    day_sell_quantity: 0,
    day_buy_value: 11250,
    day_sell_value: 0,
    pnl: 3750,
    realised: 0,
  };
  const spot = 23000;

  it('returns one piece per splitClosedReopened output, summing to the same total positionExpPnl returns', () => {
    const pieces = positionExpPnlPieces(rawRow, 'opt', spot);
    expect(pieces).toHaveLength(2); // closed + open, per the split-invariant tests elsewhere
    const sum = pieces.reduce((s, v) => (v == null ? s : s + Number(v)), 0);
    expect(sum).toBe(positionExpPnl(rawRow, 'opt', spot));
    expect(sum).toBe(18750);
  });

  it('a row with no today activity (no split) returns a single-element array', () => {
    const flatRow = { tradingsymbol: 'NIFTY24000CE', quantity: -75, average_price: 200, realised: 500, pnl: 3000 };
    const pieces = positionExpPnlPieces(flatRow, 'opt', spot);
    expect(pieces).toHaveLength(1);
    expect(pieces[0]).toBe(15500);
  });

  it('returns null (not an array of nulls) when a still-open piece has no anchor yet', () => {
    expect(positionExpPnlPieces(rawRow, 'opt', null)).toBe(null);
    expect(positionExpPnlPieces(rawRow, 'opt', 0)).toBe(null);
  });

  it('non-FO kind returns null', () => {
    expect(positionExpPnlPieces(rawRow, /** @type {any} */ ('eq'), spot)).toBe(null);
  });
});

// ============================================================================
// splitClosedReopened / _closedLifetimePnl — sign-flip fix (2026-11-27
// live incident, account ZJ6294, GOLD26NOV125000PE). Fixture values are
// the REAL Kite payload captured in daily_book for this exact position
// (scaled to contracts, matching what `_annotate_lot_size` produces):
// overnight long 300 @ avg_cost 3431.8333, 400 contracts sold today
// (exceeding the 300 overnight — a genuine oversell that flips the
// position net short 100), Kite's own `average_price`/`pnl`/`realised`
// as reported at that exact snapshot.
//
// Before the fix: `_closedLifetimePnl`'s general-branch formula
// `(exitPrice − avgCost) × closedQty` collapsed to exactly 0, because
// Kite overwrites `average_price` to the SAME blended price
// (day_sell_value / day_sell_quantity) used to compute `exitPrice` once
// a position flips sign intraday — silently erasing the whole realised
// loss on the closed overnight portion ("closed position loss shown as
// 0" + the Exp P&L total reading as a false profit, operator-observed).
// ============================================================================

describe('splitClosedReopened — sign-flip (oversold through zero) regression', () => {
  const flippedRow = {
    tradingsymbol: 'GOLD26NOV125000PE',
    account: 'ZJ6294',
    quantity: -100,            // net short 100 contracts (oversold past flat)
    average_price: 936.125,    // Kite's post-flip blended average — NOT the true 3431.8333 entry
    last_price: 706.5,
    prev_close: 2920,
    overnight_quantity: 300,   // carried long from prior sessions @ true avg_cost 3431.8333
    day_buy_quantity: 0,
    day_sell_quantity: 400,    // EXCEEDS overnight_quantity → sign flip
    day_buy_value: 0,
    day_sell_value: 374450,    // 400 contracts @ 936.125 blended
    pnl: -725749.9999,         // Kite's own lifetime pnl — confirmed reliable through the flip
    realised: 0,               // Kite's documented-unreliable field, stuck at 0
  };

  it('recovers the real realised loss on the closed overnight portion instead of 0', () => {
    const p = buildPositionRowFromBroker(flippedRow, 'live');
    const pieces = splitClosedReopened(p);
    expect(pieces).toHaveLength(2);
    const closed = pieces.find((x) => x._splitTag === 'closed');
    const open = pieces.find((x) => x._splitTag === 'open');
    expect(closed).toBeDefined();
    expect(open).toBeDefined();
    // pnl - (lastPrice - avgCost) * remainingQty = -725749.9999 - (706.5-936.125)*(-100)
    //  = -725749.9999 - 22962.5 = -748712.4999
    expect(closed.pnl).toBeCloseTo(-748712.4999, 2);
    expect(closed.realised).toBeCloseTo(-748712.4999, 2);
    // The old (buggy) formula would have given exactly 0 here — pin the
    // regression explicitly, not just the correct value.
    expect(closed.pnl).not.toBe(0);
  });

  it('the pre-fix formula would have collapsed to exactly 0 (regression guard — not a behaviour assertion)', () => {
    // exitPrice = day_sell_value / day_sell_quantity = 374450/400 = 936.125,
    // numerically identical to Kite's post-flip average_price — this is
    // the exact mechanism that erased the loss before the fix.
    const exitPrice = flippedRow.day_sell_value / flippedRow.day_sell_quantity;
    expect(exitPrice).toBe(flippedRow.average_price);
  });

  it('Exp P&L total (closed + open) reflects the real loss, not a false profit', () => {
    const total = positionExpPnl(flippedRow, 'opt', 2500);
    // Dominated by the closed leg's large realised loss regardless of the
    // open 100-lot residual's own (legitimately separate) theoretical value.
    expect(total).toBeLessThan(-600000);
  });

  it('closed-row Day P&L is unaffected by this fix (still uses the independent _closedDayPnl formula)', () => {
    const p = buildPositionRowFromBroker(flippedRow, 'live');
    const pieces = splitClosedReopened(p);
    const closed = pieces.find((x) => x._splitTag === 'closed');
    // (exitPrice - close) * closedQty = (936.125-2920)*300 = -595,162.5 —
    // unchanged by the _closedLifetimePnl fix, which only touches pnl/realised.
    expect(closed.day_change_val).toBeCloseTo(-595162.5, 1);
  });

  it('non-flip overnight-carry partial close is byte-identical to the old formula (no regression)', () => {
    // Overnight short 150, bought back 75 (NOT exceeding the overnight
    // 150) — no sign flip. Mirrors the existing positionExpPnl fixture
    // above; re-asserted here directly against splitClosedReopened's
    // output to pin that the new flip-detection branch is never taken.
    const p = buildPositionRowFromBroker({
      tradingsymbol: 'NIFTY24000CE', account: 'ACC1',
      quantity: -75, average_price: 200, last_price: 10, prev_close: 200,
      overnight_quantity: -150, day_buy_quantity: 75, day_sell_quantity: 0,
      day_buy_value: 11250, day_sell_value: 0,
      pnl: 3750, realised: 0,
    }, 'live');
    const pieces = splitClosedReopened(p);
    const closed = pieces.find((x) => x._splitTag === 'closed');
    // (avgCost - exitPrice) * closedQty = (200-150)*75 = 3750 — same value
    // the pre-fix arithmetic formula always gave for this non-flip case.
    expect(closed.pnl).toBe(3750);
    expect(closed.realised).toBe(3750);
  });
});

// ============================================================================
// legExtrinsicDisplay — item-2/item-7 fix (round 4): per-row, poll-time-
// consistent Extrinsic, options-only.
// ============================================================================

describe('legExtrinsicDisplay', () => {
  it('option: (intrinsic - ltp) * qty — cost cancels out of the subtraction', () => {
    // strike 6000, pollAnchor(underlying spot) 6100 → intrinsic 100.
    // ltp (option's own poll price) 130, qty 100, avg_cost 125 (irrelevant —
    // both terms of the ev-minus-mtm subtraction carry avg_cost, so it
    // cancels: ev - mtm = (100-cost)*100 - (130-cost)*100 = (100-130)*100).
    const c = { symbol: 'CRUDEOIL6000CE', kind: 'opt', qty: 100, avg_cost: 125, ltp: 130 };
    expect(legExtrinsicDisplay(c, 6100)).toBe(-3000);
  });

  it('futures: not applicable — always null, never a computed number (§7)', () => {
    const c = { symbol: 'CRUDEOIL25OCTFUT', kind: 'fut', qty: 10, avg_cost: 5800, ltp: 5850 };
    expect(legExtrinsicDisplay(c, 5900)).toBe(null);
  });

  it('equity/proxy legs: not applicable — extrinsic is an options-only concept', () => {
    const c = { symbol: 'RELIANCE', kind: 'eq', qty: 100, avg_cost: 2500, ltp: 2550 };
    expect(legExtrinsicDisplay(c, 2550)).toBe(null);
  });

  it('closed leg (qty=0): 0, not null — no time value remains on a flat position', () => {
    const c = { symbol: 'CRUDEOIL6000CE', kind: 'opt', qty: 0, avg_cost: 125, ltp: 130 };
    expect(legExtrinsicDisplay(c, 6100)).toBe(0);
  });

  it('draft/provisional row with no real market price (ltp<=0): null, not a fabricated number', () => {
    const c = { symbol: 'CRUDEOIL6000CE', kind: 'opt', qty: 100, avg_cost: 125, ltp: null };
    expect(legExtrinsicDisplay(c, 6100)).toBe(null);
  });

  it('missing/zero poll-time underlying spot: null, not a live-tick fallback', () => {
    const c = { symbol: 'CRUDEOIL6000CE', kind: 'opt', qty: 100, avg_cost: 125, ltp: 130 };
    expect(legExtrinsicDisplay(c, 0)).toBe(null);
    expect(legExtrinsicDisplay(c, null)).toBe(null);
  });
});

// ============================================================================
// buildPositionRowFromBroker — baseline_stale field passthrough
// (2026-11 Day P&L audit) — must travel alongside prev_settlement_pnl, same
// whitelist rule as is_orphan/pair_group_key/has_gtt above it, so the
// derivatives Legs grid's pipeline (buildCandidatePositions in pageLoad.js)
// and nav.js's isBaselineGap/baseDayPnlForPosition see it too.
// ============================================================================

describe('buildPositionRowFromBroker — baseline_stale passthrough', () => {
  it('copies baseline_stale=true through unchanged', () => {
    const p = { tradingsymbol: 'CRUDEOIL26OCT8700CE', account: 'ZG0790', baseline_stale: true };
    const row = buildPositionRowFromBroker(p, 'live');
    expect(row.baseline_stale).toBe(true);
  });

  it('defaults to false when absent (backward compat with every pre-existing caller)', () => {
    const p = { tradingsymbol: 'RELIANCE', account: 'ZG0790' };
    const row = buildPositionRowFromBroker(p, 'live');
    expect(row.baseline_stale).toBe(false);
  });

  it('coerces a non-strict-true value to false (same convention as is_orphan/has_gtt)', () => {
    const p = { tradingsymbol: 'RELIANCE', account: 'ZG0790', baseline_stale: 1 };
    const row = buildPositionRowFromBroker(p, 'live');
    expect(row.baseline_stale).toBe(false);
  });
});

// ============================================================================
// buildPositionRowFromBroker — product field passthrough (2026-11
// real-money audit fix, Bug 1) — same whitelist-drop class as
// baseline_stale/is_orphan/pair_group_key/has_gtt above: `product`
// (MIS/NRML/CNC) was never copied onto the normalised row at all, so the
// derivatives Legs grid's close-ticket opener (`closePosition` in
// +page.svelte) had no way to pre-fill the real product and silently
// defaulted every close to NRML.
// ============================================================================

describe('buildPositionRowFromBroker — product passthrough (2026-11 real-money audit fix)', () => {
  it('copies a real product value through, upper-cased', () => {
    const p = { tradingsymbol: 'NIFTY25AUG24000CE', account: 'ZG0790', product: 'mis' };
    const row = buildPositionRowFromBroker(p, 'live');
    expect(row.product).toBe('MIS');
  });

  it('defaults to null when absent — never guesses NRML/CNC', () => {
    const p = { tradingsymbol: 'RELIANCE', account: 'ZG0790' };
    const row = buildPositionRowFromBroker(p, 'live');
    expect(row.product).toBeNull();
  });

  it('survives splitClosedReopened on the intraday-round-trip branch (fully closed today)', () => {
    const p = buildPositionRowFromBroker({
      tradingsymbol: 'NIFTY25AUG24000CE', account: 'ZG0790', product: 'NRML',
      quantity: 0, overnight_quantity: 0,
      day_buy_quantity: 50, day_sell_quantity: 50,
      day_buy_value: 6000, day_sell_value: 6500,
      pnl: 500, realised: 500, unrealised: 0,
    }, 'live');
    const pieces = splitClosedReopened(p);
    expect(pieces.length).toBeGreaterThan(0);
    for (const piece of pieces) expect(piece.product).toBe('NRML');
  });

  it('survives splitClosedReopened on the closed+reopened overnight-carry branch', () => {
    const p = buildPositionRowFromBroker({
      tradingsymbol: 'NIFTY25AUG24000CE', account: 'ZG0790', product: 'MIS',
      quantity: 25, overnight_quantity: 50,
      day_buy_quantity: 0, day_sell_quantity: 25,
      day_buy_value: 0, day_sell_value: 3250,
      average_price: 120, last_price: 130, previous_close: 125,
      pnl: 500, realised: 0, unrealised: 250,
    }, 'live');
    const pieces = splitClosedReopened(p);
    expect(pieces.length).toBeGreaterThan(0);
    for (const piece of pieces) expect(piece.product).toBe('MIS');
  });
});

// ============================================================================
// buildPositionRowFromBroker — underlying_anchor_contract passthrough
// (2026-12-01, operator: "whatever you show in payoff layover for
// underlying price, show it in position legs of derivatives too and
// snapshot and other places... consistent across"). Sibling field to
// underlying_ltp on the same backend schema/enrichment pass — same
// None-when-unresolved convention, never fabricated. Feeds
// resolveUnderlying.js:pickHeldAnchorContract/resolveDisplayUnderlyingTs
// so the Legs anchor row / Snapshot grid / CSV export / NavStrip / Pulse
// all price GOLD/GOLDM/SILVER/SILVERM off the SAME real settlement-cycle
// future the Payoff overlay's marker already does.
// ============================================================================

describe('buildPositionRowFromBroker — underlying_anchor_contract passthrough', () => {
  it('copies a real anchor contract through, upper-cased', () => {
    const p = { tradingsymbol: 'GOLD26DEC150000CE', account: 'ZG0790', underlying_anchor_contract: 'gold26febfut' };
    const row = buildPositionRowFromBroker(p, 'live');
    expect(row.underlying_anchor_contract).toBe('GOLD26FEBFUT');
  });

  it('defaults to null when absent — never fabricates an anchor (missing-vs-zero convention)', () => {
    const p = { tradingsymbol: 'CRUDEOIL26JUN5800FUT', account: 'ZG0790' };
    const row = buildPositionRowFromBroker(p, 'live');
    expect(row.underlying_anchor_contract).toBeNull();
  });

  it('survives splitClosedReopened on the closed+reopened overnight-carry branch', () => {
    const p = buildPositionRowFromBroker({
      tradingsymbol: 'GOLD26DEC150000CE', account: 'ZG0790', underlying_anchor_contract: 'GOLD26FEBFUT',
      quantity: 25, overnight_quantity: 50,
      day_buy_quantity: 0, day_sell_quantity: 25,
      day_buy_value: 0, day_sell_value: 3250,
      average_price: 120, last_price: 130, previous_close: 125,
      pnl: 500, realised: 0, unrealised: 250,
    }, 'live');
    const pieces = splitClosedReopened(p);
    expect(pieces.length).toBeGreaterThan(0);
    for (const piece of pieces) expect(piece.underlying_anchor_contract).toBe('GOLD26FEBFUT');
  });
});

// ============================================================================
// buildPositionRowFromBroker — model_price passthrough (2026-12-03)
// `PositionRow.model_price` (backend/api/schemas.py) is the raw per-leg
// model-derived fair value from the frozen-vol Black-Scholes/Black-76
// reprice (feeds the derivatives Legs grid's new Model Price column via the
// `...p` spread in pageLoad.js:buildCandidatePositions). Same missing-vs-
// zero convention as every other field in this whitelist — never
// zero-filled or fabricated.
// ============================================================================

describe('buildPositionRowFromBroker — model_price passthrough (2026-12-03)', () => {
  it('copies a real model_price value through as a number', () => {
    const p = { tradingsymbol: 'NIFTY26DEC25000CE', account: 'ZG0790', model_price: 123.45 };
    const row = buildPositionRowFromBroker(p, 'live');
    expect(row.model_price).toBe(123.45);
  });

  it('defaults to null when absent — never fabricates a price (missing-vs-zero convention)', () => {
    const p = { tradingsymbol: 'RELIANCE', account: 'ZG0790' };
    const row = buildPositionRowFromBroker(p, 'live');
    expect(row.model_price).toBeNull();
  });

  it('a genuinely zero model_price survives as 0, not coerced to null (unlike prev_close\'s own `|| null` quirk)', () => {
    const p = { tradingsymbol: 'NIFTY26DEC25000CE', account: 'ZG0790', model_price: 0 };
    const row = buildPositionRowFromBroker(p, 'live');
    expect(row.model_price).toBe(0);
  });
});

// ============================================================================
// _forceBaseline / baseline_stale resolution across splitClosedReopened
// (2026-11 Day P&L audit, 6D follow-up — frontend mirror of the backend's
// `pnl_math.baseline_gap_day_pnl_substitute` fix).
//
// `_forceBaseline` is the one place `splitClosedReopened` computes an
// explicit, deliberate baseline for a derived split piece. Before this
// fix, a piece spread from a `baseline_stale: true` original row carried
// that flag through unchanged — and because `baseDayPnlForPosition`
// short-circuits on `isBaselineGap(row)` BEFORE ever consulting
// `prev_settlement_pnl`, a later re-call to `baseDayPnlForPosition(piece)`
// (e.g. the derivatives page's `_candDayPnl`, which runs on exactly these
// split pieces) would silently ignore the baseline `_forceBaseline` just
// computed and return the gap substitute instead. `_forceBaseline` now
// clears `baseline_stale` on the piece it builds, since forcing an
// explicit baseline genuinely resolves that one derived row's gap.
//
// These tests assert the SUM-CONSERVATION property end to end: every
// `splitClosedReopened` branch that can see `baseline_stale: true` on its
// input (only the oq≠0 branches — `is_baseline_gap` requires a non-zero
// overnight carry, so the oq=0 branches structurally never see it) must
// produce pieces whose `baseDayPnlForPosition` sums back EXACTLY to
// `baseDayPnlForPosition` of the original unsplit row.
// ============================================================================

describe('splitClosedReopened — baseline_stale resolution (2026-11 6D follow-up)', () => {
  it('oq=0 branches never see baseline_stale=true (is_baseline_gap requires a non-zero overnight carry)', () => {
    // Sanity/documentation check — not exercising a real backend response,
    // just confirming the precondition every test below relies on.
    const p = buildPositionRowFromBroker({
      tradingsymbol: 'NIFTY25AUG24000CE', account: 'ACC1',
      quantity: 0, overnight_quantity: 0,
      day_buy_quantity: 50, day_sell_quantity: 50,
      day_buy_value: 6000, day_sell_value: 6500, pnl: 500,
      baseline_stale: true, // a hypothetical malformed backend row
    }, 'live');
    // buildPositionRowFromBroker copies baseline_stale through verbatim —
    // the real backend is the one that never emits this combination (see
    // pnl_math.is_baseline_gap's own overnight_qty!=0 requirement).
    expect(p.baseline_stale).toBe(true);
  });

  it('oq!=0, partial close (still open): both pieces resolve baseline_stale=false, and their baseDayPnlForPosition sums back to the original gap-row substitute', () => {
    const p = buildPositionRowFromBroker({
      tradingsymbol: 'NIFTY25AUG24000CE', account: 'ACC1',
      quantity: 50,               // still open — broker qty != 0
      overnight_quantity: 100,    // overnight long
      day_buy_quantity: 0, day_sell_quantity: 50,
      day_buy_value: 0, day_sell_value: 7000,   // exit price 140
      average_price: 120, last_price: 130, prev_close: 125,
      pnl: 2000,                  // lifetime pnl — the gap substitute value
      baseline_stale: true,       // broker-confirmed carry, no resolved baseline
    }, 'live');

    expect(isBaselineGap(p)).toBe(true);
    const originalDayPnl = baseDayPnlForPosition(p);
    expect(originalDayPnl).toBe(2000); // substitute = p.pnl, never a hard 0

    const pieces = splitClosedReopened(p);
    expect(pieces).toHaveLength(2);
    const closed = pieces.find((x) => x._splitTag === 'closed');
    const open = pieces.find((x) => x._splitTag === 'open');

    // The gap is genuinely resolved for each derived piece — a forced,
    // explicit baseline was just computed for it.
    expect(closed.baseline_stale).toBe(false);
    expect(open.baseline_stale).toBe(false);

    // (exitPrice - close) * closedQty = (140-125)*50 = 750
    expect(baseDayPnlForPosition(closed)).toBeCloseTo(750, 6);
    // originalDayPnl - closed_day_pnl = 2000 - 750 = 1250
    expect(baseDayPnlForPosition(open)).toBeCloseTo(1250, 6);

    // Sum-conservation: the split must never create or destroy Day P&L.
    expect(baseDayPnlForPosition(closed) + baseDayPnlForPosition(open))
      .toBeCloseTo(originalDayPnl, 6);
  });

  it('oq!=0, fully closed today (brokerQty=0): the single output row resolves baseline_stale=false and matches the original gap-row substitute exactly', () => {
    const p = buildPositionRowFromBroker({
      tradingsymbol: 'NIFTY25AUG24000CE', account: 'ACC1',
      quantity: 0,                 // fully closed
      overnight_quantity: 100,
      day_buy_quantity: 0, day_sell_quantity: 100,
      day_buy_value: 0, day_sell_value: 14000,
      average_price: 120, last_price: 130, prev_close: 125,
      pnl: 1800,
      baseline_stale: true,
    }, 'live');

    const originalDayPnl = baseDayPnlForPosition(p);
    expect(originalDayPnl).toBe(1800);

    const pieces = splitClosedReopened(p);
    expect(pieces).toHaveLength(1);
    const [row] = pieces;
    expect(row.baseline_stale).toBe(false);
    expect(baseDayPnlForPosition(row)).toBeCloseTo(originalDayPnl, 6);
  });
});
