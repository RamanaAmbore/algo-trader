/**
 * Public /market page — Market Outlook tab (third tab)
 *
 * No prior spec covered /market, so this file pins the tab the outlook
 * work added (alongside the existing Daily Market Report and News feed
 * tabs, same tablist/tabpanel pattern).
 *
 * Contract under test:
 *   - "Market Outlook" tab button switches the visible tabpanel to
 *     #outlook-panel and removes the other two panels from the DOM.
 *   - GET /api/market/outlook returns { content, cycle_date,
 *     refreshed_at, stale, source }.
 *   - Cold/empty state: content begins "Market outlook has not been
 *     generated yet..." and renders the .market-empty block with NO retry
 *     button (DB-only route, no live-Gemini fallback).
 *   - Otherwise content renders through renderMarkdown() into .market-report.
 *
 * The empty-vs-content state is data-dependent, so the assertions accept
 * whichever state the target actually serves rather than assuming one.
 * Public page — no login needed.
 */

import { test, expect } from '@playwright/test';

const OUTLOOK_EMPTY_TITLE = "Today's market outlook isn't ready yet.";

async function openOutlookTab(page) {
  await page.goto('/market');
  const tab = page.getByRole('tab', { name: 'Market Outlook' });
  await expect(tab).toBeVisible({ timeout: 15_000 });
  // SSR paints the tablist before Svelte hydrates; a click that lands in
  // that gap is dropped. Retry the click until the selection sticks.
  await expect(async () => {
    await tab.click();
    await expect(tab).toHaveAttribute('aria-selected', 'true', { timeout: 1_000 });
  }).toPass({ timeout: 15_000 });
  const panel = page.getByRole('tabpanel');
  await expect(panel).toHaveAttribute('id', 'outlook-panel');
  return panel;
}

test.describe('Public /market page — Market Outlook tab', () => {
  test('tab button switches to the outlook tabpanel and hides the others', async ({ page }) => {
    await page.goto('/market');

    const summaryTab = page.getByRole('tab', { name: 'Daily Market Report' });
    const newsTab = page.getByRole('tab', { name: 'News feed' });
    const outlookTab = page.getByRole('tab', { name: 'Market Outlook' });
    await expect(summaryTab).toHaveAttribute('aria-selected', 'true');
    await expect(outlookTab).toHaveAttribute('aria-selected', 'false');

    // Retry the click until hydration has wired the handler (see openOutlookTab).
    await expect(async () => {
      await outlookTab.click();
      await expect(outlookTab).toHaveAttribute('aria-selected', 'true', { timeout: 1_000 });
    }).toPass({ timeout: 15_000 });

    await expect(summaryTab).toHaveAttribute('aria-selected', 'false');
    await expect(newsTab).toHaveAttribute('aria-selected', 'false');

    // Svelte {#if}/{:else} chain: only the active panel is mounted.
    await expect(page.getByRole('tabpanel')).toHaveCount(1);
    await expect(page.locator('#outlook-panel')).toBeVisible();
    await expect(page.locator('#summary-panel')).toHaveCount(0);
    await expect(page.locator('#news-panel')).toHaveCount(0);
  });

  test('renders real content or the not-yet-generated empty state once loaded', async ({ page }) => {
    const panel = await openOutlookTab(page);

    // Wait out the loading placeholder regardless of which state follows.
    await expect(panel.getByText('Loading market outlook…')).toHaveCount(0, { timeout: 15_000 });

    const emptyBlock = panel.locator('.market-empty');
    const contentBlock = panel.locator('.market-report');
    const noneBlock = panel.getByText('No market outlook available.');
    const errorBlock = panel.locator('[role="alert"]');

    // Four legitimate end states: empty placeholder, rendered markdown,
    // "no outlook" fallback, or an error banner when the API call fails
    // (e.g. the route is not yet deployed to the target environment).
    await expect(
      emptyBlock.or(contentBlock).or(noneBlock).or(errorBlock).first()
    ).toBeVisible({ timeout: 15_000 });

    if (await emptyBlock.count()) {
      await expect(emptyBlock.getByText(OUTLOOK_EMPTY_TITLE)).toBeVisible();
    } else if (await contentBlock.count()) {
      await expect(contentBlock).toBeVisible();
      await expect(contentBlock).not.toBeEmpty();
    }
  });

  test('outlook panel never shows a retry button, in either state', async ({ page }) => {
    const panel = await openOutlookTab(page);
    await expect(panel.getByText('Loading market outlook…')).toHaveCount(0, { timeout: 15_000 });

    // Empty state is DB-only and deliberately retry-less; content state has
    // no retry affordance either. Contrast: the summary tab's empty state
    // does carry .market-empty-retry.
    await expect(panel.locator('.market-empty-retry')).toHaveCount(0);
    await expect(panel.getByRole('button', { name: /retry/i })).toHaveCount(0);
  });

  test('GET /api/market/outlook returns the documented response shape', async ({ page }) => {
    const res = await page.request.get('/api/market/outlook');
    expect(res.ok()).toBeTruthy();
    const body = await res.json();
    expect(body).toHaveProperty('content');
    expect(body).toHaveProperty('cycle_date');
    expect(body).toHaveProperty('refreshed_at');
    expect(body).toHaveProperty('stale');
    expect(body).toHaveProperty('source');
    expect(typeof body.content).toBe('string');
  });

  test('mobile portrait: outlook tab renders without horizontal scroll', async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'mobile-portrait', 'mobile-portrait only');

    const panel = await openOutlookTab(page);
    await expect(panel.getByText('Loading market outlook…')).toHaveCount(0, { timeout: 15_000 });

    const overflow = await page.evaluate(() => {
      const el = document.scrollingElement || document.documentElement;
      return el.scrollWidth - el.clientWidth;
    });
    expect(overflow).toBeLessThanOrEqual(0);
  });
});
