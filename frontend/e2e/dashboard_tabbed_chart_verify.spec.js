// Verify the dashboard's Intraday/Performance tabbed card + the
// Capital/Equity header-timestamp removal + the chart x-axis label
// removal. Targets dev.ramboq.com by default; pass BASE_URL for prod.
//
// Run:
//   BASE_URL=https://dev.ramboq.com npx playwright test dashboard_tabbed_chart_verify.spec.js --workers=1 --project=chromium-desktop

import { test, expect } from '@playwright/test';

const BASE = process.env.BASE_URL || 'https://dev.ramboq.com';
const _AUTH_PASS = process.env.PLAYWRIGHT_PASS || 'admin1234';

test(`dashboard tabbed chart + header cleanup [${BASE}]`, async ({ page }) => {
  let tok = null;
  for (const u of ['ambore', 'rambo']) {
    const r = await page.request.post(`${BASE}/api/auth/login`, {
      data: { username: u, password: _AUTH_PASS },
    });
    if (r.ok()) { tok = (await r.json()).access_token; break; }
  }
  if (!tok) throw new Error(`login failed against ${BASE}`);
  await page.context().addInitScript((t) => { sessionStorage.setItem('ramboq_token', t); }, tok);
  await page.context().setExtraHTTPHeaders({ Authorization: `Bearer ${tok}` });

  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto(`${BASE}/dashboard`, { waitUntil: 'networkidle' });
  await page.waitForTimeout(3500);

  // (a) Row-1 right card now carries TWO tabs — Intraday + Performance —
  //     inside its header tab strip. The header used a .mp-section-label
  //     before; now it should host .cap-eq-tabs (same idiom as the
  //     Capital|Equity card on the left).
  const chartCard = page.locator('.row1-col-chart').first();
  await expect(chartCard).toBeVisible();
  const chartTabs = chartCard.locator('.cap-eq-tabs').first();
  await expect(chartTabs).toBeVisible();
  const tabButtons = chartTabs.locator('button');
  await expect(tabButtons).toHaveCount(2);
  await expect(tabButtons.nth(0)).toHaveText('Intraday');
  await expect(tabButtons.nth(1)).toHaveText('Performance');

  // (a) Default tab is Intraday — the SVG should be visible.
  const eqSvg = chartCard.locator('svg.eq-svg').first();
  // The empty-state div may render instead of SVG when no equity data
  // exists. Accept either: at least one of the two should be visible.
  const eqEmpty = chartCard.locator('.eq-empty').first();
  const intradayVisible = (await eqSvg.isVisible().catch(() => false))
                       || (await eqEmpty.isVisible().catch(() => false));
  expect(intradayVisible, 'Intraday panel is rendered by default').toBe(true);

  // (b) Click Performance — PnlAnalysis renders. Earlier the standalone
  //     P&L Analysis card had a "P&L ANALYSIS" mp-section-label; that
  //     should NOT exist anymore (the standalone full-width card was
  //     retired in favour of the tab).
  await tabButtons.nth(1).click();
  await page.waitForTimeout(500);
  // The intraday SVG should now be hidden (parent div has [hidden]).
  // PnlAnalysis-specific surfaces should be visible — e.g., the
  // benchmark range presets that PnlAnalysis renders.
  // Use a loose check: a Select / preset chip / "Benchmark" text appears.
  const pnlBody = chartCard.locator('.card-body').nth(1);
  await expect(pnlBody).toBeVisible();
  // The standalone old card is gone — assert no full-width
  // .dash-pnl-details container exists.
  await expect(page.locator('.dash-pnl-details')).toHaveCount(0);

  // (c) Switch back to Intraday tab.
  await tabButtons.nth(0).click();
  await page.waitForTimeout(300);

  await page.screenshot({
    path: `test-results/dashboard-chart-tabbed-${BASE.includes('dev') ? 'dev' : 'prod'}.png`,
  });

  // (d) Capital/Equity card header — bucket-refresh-chip is GONE.
  const capEqCard = page.locator('.cap-eq-tabbed').first();
  await expect(capEqCard).toBeVisible();
  await expect(capEqCard.locator('.bucket-refresh-chip')).toHaveCount(0);

  // (e) Intraday SVG: x-axis text labels removed. Earlier the chart
  //     rendered HH:MM text under the curve (text-anchor="middle" near
  //     y=CHART_H-6). We can probe by counting how many <text> elements
  //     sit in the bottom 10 px of the chart viewBox region — should be
  //     zero now. The y-axis labels render with text-anchor="start" on
  //     the RIGHT edge so they don't interfere.
  if (await eqSvg.isVisible().catch(() => false)) {
    const bottomTextCount = await eqSvg.locator('text[text-anchor="middle"]').count();
    expect(bottomTextCount, 'no x-axis HH:MM text labels on intraday chart').toBe(0);
  }
});

// 2026-12-01 operator report: "intraday p&l charts in dashboard are also
// not updated correctly". Root cause: the equity curve's rightmost plotted
// point came ONLY from the backend's ~5-minute-cadence `_intraday_equity`
// poll, while the "P&L TODAY" stat overlay directly above it is live
// (poll/tick-driven via baseDayPnlForPosition). The two could disagree by
// up to 5 minutes' worth of market movement. Fix: a derived live tail
// point (sourced from the SAME shared getters the stat overlay uses) is
// appended to the display-only points array, so the curve's right edge
// always agrees with the overlay. This test pins that: hovering at the
// chart's right edge must show a ΔH+ΔP tooltip value matching the P&L
// TODAY stat, on both desktop and mobile viewports.
for (const vp of [
  { name: 'desktop', width: 1440, height: 1000 },
  { name: 'mobile',  width: 390,  height: 844 },
]) {
  test(`dashboard intraday chart right-edge matches live P&L TODAY stat — ${vp.name} [${BASE}]`, async ({ page }) => {
    let tok = null;
    for (const u of ['ambore', 'rambo']) {
      const r = await page.request.post(`${BASE}/api/auth/login`, {
        data: { username: u, password: _AUTH_PASS },
      });
      if (r.ok()) { tok = (await r.json()).access_token; break; }
    }
    if (!tok) throw new Error(`login failed against ${BASE}`);
    await page.context().addInitScript((t) => { sessionStorage.setItem('ramboq_token', t); }, tok);
    await page.context().setExtraHTTPHeaders({ Authorization: `Bearer ${tok}` });

    await page.setViewportSize({ width: vp.width, height: vp.height });
    await page.goto(`${BASE}/dashboard`, { waitUntil: 'networkidle' });
    await page.waitForTimeout(3500);

    const chartCard = page.locator('.row1-col-chart').first();
    const eqSvg = chartCard.locator('svg.eq-svg').first();

    // No data for this account right now (fresh demo/empty book) —
    // nothing to compare; the empty-state assertion above already
    // covers that structural branch.
    if (!(await eqSvg.isVisible().catch(() => false))) {
      test.skip(true, 'Intraday chart has no data to compare on this account/session');
      return;
    }

    const statVal = chartCard
      .locator('.eq-stat', { has: page.locator('.eq-stat-k', { hasText: 'P&L TODAY' }) })
      .locator('.eq-stat-v')
      .first();
    const statText = (await statVal.innerText()).trim();
    if (statText === '—') {
      test.skip(true, 'P&L TODAY stat has no value yet (no positions/holdings poll landed)');
      return;
    }
    const statNum = Number(statText.replace(/[₹,+]/g, ''));
    expect(Number.isFinite(statNum), `P&L TODAY stat parses as a number: "${statText}"`).toBe(true);

    const box = await eqSvg.boundingBox();
    expect(box, 'eq-svg has a bounding box').toBeTruthy();
    // Hover 1px inside the right edge — _eqMouseMove maps this to the
    // domain's tMax, which (post-fix) is always the live tail point.
    await page.mouse.move(box.x + box.width - 1, box.y + box.height / 2);
    await page.waitForTimeout(200);

    const tooltipRow = chartCard.locator('.chart-tooltip-row', {
      has: page.locator('.chart-tooltip-label', { hasText: 'ΔH+ΔP' }),
    }).first();
    await expect(tooltipRow).toBeVisible();
    const tooltipText = (await tooltipRow.locator('.chart-tooltip-value').innerText()).trim();
    const tooltipNum = Number(tooltipText.replace(/[₹,+]/g, ''));
    expect(Number.isFinite(tooltipNum), `tooltip value parses as a number: "${tooltipText}"`).toBe(true);

    // Both numbers are ₹-rounded integers off the same live figure —
    // allow a small tolerance for a poll landing between the two reads.
    expect(Math.abs(tooltipNum - statNum), 'chart right-edge matches P&L TODAY stat').toBeLessThanOrEqual(5);
  });
}
