import { test, expect } from '@playwright/test';
import { DemoApi, AMSTERDAM } from '../support/api';

/**
 * The API from the outside, without a browser: Playwright's request context
 * against the same demo server the browser tests use.
 */
test.describe('API contract (request context, no browser)', () => {
  test('/healthz answers 200 with ok', async ({ request }) => {
    const api = new DemoApi(request);
    const response = await api.health();
    expect(response.status()).toBe(200);
    expect(await response.json()).toMatchObject({ status: 'ok' });
  });

  test('/openapi.json documents the four API endpoints and nothing else', async ({ request }) => {
    const api = new DemoApi(request);
    const response = await api.openapi();
    expect(response.ok()).toBeTruthy();
    const spec = (await response.json()) as { paths: Record<string, unknown> };
    // /healthz is deliberately kept out of the schema: it is an operational
    // probe, not part of the API a client integrates against.
    expect(Object.keys(spec.paths).sort()).toEqual(['/api/airports', '/api/geocode', '/api/reverse', '/api/search']);
  });

  test('a return date on the departure day is a 422 that names the rule', async ({ request }) => {
    const api = new DemoApi(request);
    const response = await api.search({
      ...AMSTERDAM, destination: 'ARN', departure_date: '2026-09-01', return_date: '2026-09-01',
    });
    expect(response.status()).toBe(422);
    const body = (await response.json()) as { detail: Array<{ msg: string }> };
    expect(body.detail.map((d) => d.msg).join(' ')).toContain('return_date must be after departure_date');
  });

  test('a two-adult search is answered by the demo, from the mock provider', async ({ request }) => {
    const api = new DemoApi(request);
    const response = await api.search({ ...AMSTERDAM, destination: 'ARN', departure_date: '2026-09-01', adults: 2 });
    expect(response.status()).toBe(200);
    const data = (await response.json()) as {
      demo: boolean; provider: string; adults: number; drive_times_estimated: boolean;
      results: Array<{ cost: { total_eur: number; passengers: number } }>;
    };
    expect(data).toMatchObject({ demo: true, provider: 'mock', adults: 2, drive_times_estimated: true });
    expect(data.results.length).toBeGreaterThan(0);
    for (const r of data.results) {
      expect(r.cost.passengers).toBe(2);
      expect(r.cost.total_eur).toBeGreaterThan(0);
    }
  });
});
