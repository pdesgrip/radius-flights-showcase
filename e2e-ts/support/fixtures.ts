import { test as base, expect, type Page } from '@playwright/test';
import { SearchPage } from '../pages/SearchPage';

/** The key the page uses to remember a visitor's start location and settings. */
export const PREFS_KEY = 'radius.prefs.v1';

/** The town the Python suite seeds as well — every expectation about which
 *  airports are in range was written from here. */
export const HOME = { name: 'Oldenzaal, NL', lat: 52.3127, lon: 6.9291 } as const;

/** The mock provider seeds its fares from the departure date: pin it, or the
 *  results change daily and assertions rot. */
export const PINNED_DATE = '2026-09-01';

/**
 * Store a remembered location BEFORE the page's own script runs, so the page
 * behaves as a returning visitor and searches on load. Only when nothing is
 * stored yet, and inside try/catch: a test that blocks storage must not die
 * here (mirrors tests_ui/seed.py).
 */
export async function seedReturningVisitor(page: Page, home: typeof HOME = HOME): Promise<void> {
  const stored = JSON.stringify({ v: 1, location: home });
  await page.addInitScript(
    ({ key, value }) => {
      try {
        if (localStorage.getItem(key) === null) localStorage.setItem(key, value);
      } catch {
        /* storage blocked: a first visit, which is also fine */
      }
    },
    { key: PREFS_KEY, value: stored },
  );
}

type Fixtures = {
  /** A first visit: nothing remembered, nothing searched yet. */
  firstVisit: SearchPage;
  /** A returning visitor with results on screen and the date pinned. */
  returningVisitor: SearchPage;
};

export const test = base.extend<Fixtures>({
  firstVisit: async ({ page }, use) => {
    const search = new SearchPage(page);
    await search.open();
    await use(search);
  },
  returningVisitor: async ({ page }, use) => {
    await seedReturningVisitor(page);
    const search = new SearchPage(page);
    await search.open();
    await search.pinDepartureDate(PINNED_DATE);
    await expect(search.resultCards.first()).toBeVisible();
    await search.expectSettled();
    await use(search);
  },
});

export { expect };
