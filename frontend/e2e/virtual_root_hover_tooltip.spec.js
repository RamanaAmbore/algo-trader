/**
 * virtual_root_hover_tooltip.spec.js
 *
 * Validates that virtual MCX/CDS root display labels (GOLDM, GOLDM.NEXT,
 * CRUDEOIL, etc.) carry a native `title` attribute showing the actual
 * resolved contract (e.g. "GOLDM26JULFUT") on hover.
 *
 * Five quality dimensions:
 *  1. SSOT     — resolveVirtual from rootOf.js is the sole resolver;
 *                grep confirms symRenderer calls it and not a local copy.
 *  2. Perf     — assertions are static DOM checks (no polling loops).
 *  3. Stale    — grep confirms no inline virtual→contract resolution
 *                outside rootOf.js in symRenderer path.
 *  4. Reusable — LegLabel.svelte uses the same `title={sym}` pattern;
 *                grep confirms it.
 *  5. UX       — non-virtual equity row (RELIANCE) has no redundant
 *                `title` attribute on the sym-main span.
 *
 * Run:
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *   npx playwright test e2e/virtual_root_hover_tooltip.spec.js \
 *   --project=chromium-desktop --project=mobile-portrait --workers=1
 */

import { test, expect } from '@playwright/test';

const USER = process.env.PLAYWRIGHT_USER || 'rambo';
const PASS = process.env.PLAYWRIGHT_PASS || 'admin1234';

// ---------------------------------------------------------------------------
// Static source-code checks (no server needed)
// ---------------------------------------------------------------------------

test('SSOT: symRenderer imports resolveVirtual from rootOf.js', async () => {
  const { readFileSync } = await import('fs');
  const src = readFileSync('src/lib/MarketPulse.svelte', 'utf8');
  // Import line must include resolveVirtual from rootOf.js
  expect(src).toMatch(/import\s*\{[^}]*resolveVirtual[^}]*\}\s*from\s*['"].*rootOf\.js['"]/);
});

test('SSOT: symRenderer uses resolveVirtual for title computation (via _symCellClasses)', async () => {
  const { readFileSync } = await import('fs');
  const src = readFileSync('src/lib/MarketPulse.svelte', 'utf8');
  // STALE ASSERTION FIXED (2026-12-03): `resolveVirtual()`/the title
  // computation were extracted out of `symRenderer` itself into a shared
  // helper, `_symCellClasses(row, main, applyOptTint)`, which symRenderer
  // now calls (destructuring `{ optClass, symTitle }`) — the resolve+title
  // logic still lives on this exact call path, just one function over.
  const fnStart = src.indexOf('function symRenderer(');
  expect(fnStart).toBeGreaterThan(0);
  const fnEnd = src.indexOf('\n  }', fnStart + 1);
  const fn = src.slice(fnStart, fnEnd + 4);
  expect(fn).toContain('_symCellClasses(');
  expect(fn).toContain('symTitle');

  const helperStart = src.indexOf('function _symCellClasses(');
  expect(helperStart).toBeGreaterThan(0);
  const helperEnd = src.indexOf('\n  }', helperStart + 1);
  const helperFn = src.slice(helperStart, helperEnd + 4);
  expect(helperFn).toContain('resolveVirtual(');
  expect(helperFn).toContain('symTitle');
  expect(helperFn).toContain('title=');
});

test('SSOT: LegLabel.svelte has title={sym} on virtual label span', async () => {
  const { readFileSync } = await import('fs');
  const src = readFileSync('src/lib/LegLabel.svelte', 'utf8');
  // The virtual branch span must carry title={sym}
  expect(src).toMatch(/\{#if _virtualLabel\}[\s\S]*?<span[^>]*title=\{sym\}[^>]*>/);
});

test('SSOT: PerformancePage symRenderers set title when display differs from raw', async () => {
  const { readFileSync } = await import('fs');
  const src = readFileSync('src/lib/PerformancePage.svelte', 'utf8');
  // Both renderer functions must set title attribute
  expect(src).toContain("setAttribute('title', sym)");
});

test('SSOT: derivatives page underlying-anchor row carries a title attribute', async () => {
  const { readFileSync } = await import('fs');
  const src = readFileSync('src/routes/(algo)/admin/derivatives/+page.svelte', 'utf8');
  // STALE ASSERTION FIXED (2026-12-03): `title={c.symbol}` no longer
  // appears anywhere in this file. CandidateLegRow.svelte's own `.cand-sym`
  // span stopped applying the virtual-root (rootOfLabel) display branch to
  // real leg rows on 2026-11-29 — a held future now always shows its own
  // full real symbol via `formatSymbol()`, never a virtual root, so that
  // branch (and its title) is gone. The derivatives page's ONE remaining
  // virtual-root display surface is the Legs-grid underlying-anchor row
  // (`legsUnderlyingAnchor`, e.g. bare "GOLD" standing in for the real
  // dated contract "GOLD26DECFUT") — now also clickable (2026-12-03,
  // `openAnchorTicket`/`_anchorIsTradable`), so its title doubles as both
  // tooltip and click affordance.
  const anchorRowStart = src.indexOf('class="cand-row-underlying-anchor"');
  expect(anchorRowStart).toBeGreaterThan(0);
  const anchorRowBlock = src.slice(anchorRowStart, anchorRowStart + 1200);
  expect(anchorRowBlock).toContain('title={_anchorClickable');
  expect(anchorRowBlock).toContain('underlying spot');
});

test('Stale: no inline virtual resolution in symRenderer outside resolveVirtual call', async () => {
  const { readFileSync } = await import('fs');
  const src = readFileSync('src/lib/MarketPulse.svelte', 'utf8');
  const fnStart = src.indexOf('function symRenderer(');
  const fnEnd = src.indexOf('\n  }', fnStart + 1);
  const fn = src.slice(fnStart, fnEnd + 4);
  // Should not contain manual _NEXT string substitution or hardcoded root map access
  expect(fn).not.toMatch(/_mcx\s*\[|_cds\s*\[/);
  // Should not duplicate the rootOf logic inline
  expect(fn).not.toMatch(/slots\[0\]|slots\[1\]/);
});

// ---------------------------------------------------------------------------
// Runtime DOM checks
// ---------------------------------------------------------------------------

async function signIn(page) {
  await page.goto('/signin', { waitUntil: 'domcontentloaded' });
  await page.locator('input[name="username"], input#username, input#s-user').first().fill(USER);
  await page.locator('input[name="password"], input#password, input#s-pass').first().fill(PASS);
  await page.locator('button.btn-primary, button[type="submit"].btn-primary').first().click();
  await page.waitForURL(/^(?!.*\/signin).*$/, { timeout: 15_000 });
  for (let i = 0; i < 10; i++) {
    const has = await page.evaluate(() => !!sessionStorage.getItem('ramboq_token'));
    if (has) break;
    await new Promise((r) => setTimeout(r, 300));
  }
}

test.describe('Pulse virtual-root symbol cells', () => {
  test.setTimeout(60_000);
  // `waitUntil: 'networkidle'` reliably hits the 60s timeout on /pulse —
  // the page opens a persistent SSE connection (/api/quotes/stream) plus
  // ongoing poll cycles, so the network never genuinely goes idle (2026-12-03
  // fix, found while verifying an unrelated change to this same file). Each
  // test already does its own explicit `page.waitForSelector('.ag-row', ...)`
  // right after goto, which is the real readiness signal — `domcontentloaded`
  // + that explicit wait is both correct and far more reliable here.

  test('MCX front-month virtual symbol cell has title = resolved contract', async ({ page }) => {
    await signIn(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

    // Wait for the grid to paint at least one row
    await page.waitForSelector('.ag-row', { timeout: 20_000 });

    // Find any sym-main span whose text is a bare alpha MCX virtual root
    // (e.g. "GOLDM", "CRUDEOIL", "SILVER") — these are the virtual labels.
    // They must carry a title attribute pointing to the actual contract.
    const virtualCells = await page.locator('.sym-main').filter({
      hasText: /^(GOLDM|CRUDEOIL|SILVER|NATURALGAS|COPPER|ZINC|LEAD|ALUMINIUM|NICKEL|USDINR|EURINR|GBPINR|JPYINR)$/
    }).all();

    // Only assert if the instruments cache has resolved at least one virtual row.
    // If zero such rows exist (closed hours, no positions/movers), skip gracefully.
    if (virtualCells.length === 0) {
      console.log('No virtual MCX root rows found on /pulse — skipping runtime DOM check.');
      return;
    }

    for (const cell of virtualCells.slice(0, 3)) {
      const titleAttr = await cell.getAttribute('title');
      // Title must be set and must look like a raw Kite futures contract
      // (contains digits, ends with FUT).
      expect(titleAttr).toBeTruthy();
      expect(titleAttr).toMatch(/\d{2}[A-Z]{3}FUT$/i);
    }
  });

  test('MCX back-month (.NEXT) virtual symbol cell has title = back-month contract', async ({ page }) => {
    await signIn(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.ag-row', { timeout: 20_000 });

    // Back-month cells display as "GOLDM.NEXT", "CRUDEOIL.NEXT", etc.
    const nextCells = await page.locator('.sym-main').filter({
      hasText: /\.NEXT$/
    }).all();

    if (nextCells.length === 0) {
      console.log('No .NEXT virtual rows found on /pulse — skipping runtime check.');
      return;
    }

    for (const cell of nextCells.slice(0, 3)) {
      const titleAttr = await cell.getAttribute('title');
      expect(titleAttr).toBeTruthy();
      expect(titleAttr).toMatch(/\d{2}[A-Z]{3}FUT$/i);
    }
  });

  test('UX: non-virtual equity row (RELIANCE or NIFTY) has no title on sym-main', async ({ page }) => {
    await signIn(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.ag-row', { timeout: 20_000 });

    // Find equity / index cells — these should NOT have a title attribute
    // since display label equals the tradingsymbol.
    const equityCells = await page.locator('.sym-main').filter({
      hasText: /^(RELIANCE|INFY|TCS|HDFCBANK|NIFTY 50)$/
    }).all();

    if (equityCells.length === 0) {
      console.log('No equity rows found on /pulse — skipping UX check.');
      return;
    }

    for (const cell of equityCells.slice(0, 3)) {
      const titleAttr = await cell.getAttribute('title');
      // Equity sym-main must NOT have a title (no redundant tooltip)
      expect(titleAttr).toBeNull();
    }
  });
});
