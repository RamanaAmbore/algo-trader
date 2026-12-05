/**
 * marketOutlookApi.test.js — Vitest unit test for the new `fetchOutlook()`
 * helper in api.js (Market Outlook third tab, PLAN.md Part C).
 *
 * Five quality dimensions:
 *  1. SSOT  — calls the exact GET /api/market/outlook route registered on
 *             MarketController (`@get("/outlook")` nested under `path =
 *             "/api/market"` in backend/api/routes/market.py)
 *  2. Perf  — pure unit, no real network; globalThis.fetch mocked
 *  3. Stale — guards against a path typo (e.g. `/outlook/` or a missing
 *             `/market` prefix) silently 404ing in production
 *  4. Reuse — exercises the same shared `_get` pipeline `fetchMarket`/
 *             `fetchNews` already use, not a bespoke fetch call
 *  5. UX    — resolves the full `MarketOutlookResponse` shape
 *             (content/cycle_date/refreshed_at/stale/source) unchanged,
 *             so the page can read `data.content` etc. directly
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

// api.js calls authStore.getToken() in _authHeaders() — stub so the module
// resolves in a non-browser test env, same pattern as exchangeScheduleApi.test.js.
vi.mock('$lib/stores', () => ({
  authStore: {
    getToken: vi.fn(() => null),
    logout: vi.fn(),
  },
}));

import { fetchMarket, fetchNews, fetchOutlook } from '$lib/api';

function makeFetchResponse(body, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? 'OK' : 'Error',
    json: async () => body,
    headers: { get: () => null },
  };
}

let fetchSpy;

beforeEach(() => {
  fetchSpy = vi.fn();
  globalThis.fetch = fetchSpy;
});

afterEach(() => {
  vi.restoreAllMocks();
  delete globalThis.fetch;
});

describe('fetchOutlook', () => {
  it('calls GET /api/market/outlook', async () => {
    const payload = {
      content: 'Qualitative thesis text.',
      cycle_date: '2026-12-04',
      refreshed_at: '04 Dec 2026, 08:30 IST',
      stale: false,
      source: 'live',
    };
    fetchSpy.mockResolvedValue(makeFetchResponse(payload));

    const result = await fetchOutlook();

    expect(fetchSpy).toHaveBeenCalledOnce();
    const [url, init] = fetchSpy.mock.calls[0];
    expect(url).toBe('/api/market/outlook');
    expect(init.method).toBe('GET');
    expect(result).toEqual(payload);
  });

  it('passes no body on GET', async () => {
    fetchSpy.mockResolvedValue(makeFetchResponse({}));
    await fetchOutlook();
    const [, init] = fetchSpy.mock.calls[0];
    expect(init.body).toBeUndefined();
  });
});

// Sibling coverage — fetchMarket/fetchNews had no prior Vitest coverage;
// pinned here alongside fetchOutlook so all three market-page fetchers on
// this page share one SSOT-guarding test file.
describe('fetchMarket / fetchNews (sibling SSOT guard)', () => {
  it('fetchMarket calls GET /api/market/', async () => {
    fetchSpy.mockResolvedValue(makeFetchResponse({ content: 'x' }));
    await fetchMarket();
    const [url, init] = fetchSpy.mock.calls[0];
    expect(url).toBe('/api/market/');
    expect(init.method).toBe('GET');
  });

  it('fetchNews calls GET /api/news/', async () => {
    fetchSpy.mockResolvedValue(makeFetchResponse({ items: [] }));
    await fetchNews();
    const [url, init] = fetchSpy.mock.calls[0];
    expect(url).toBe('/api/news/');
    expect(init.method).toBe('GET');
  });
});
