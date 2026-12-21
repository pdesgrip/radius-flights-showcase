import { test, expect, seedReturningVisitor, PINNED_DATE } from '../support/fixtures';
import { SearchPage } from '../pages/SearchPage';

test.describe('"Use my location" when the browser has no geolocation', () => {
  test('explains itself instead of doing nothing', async ({ page }) => {
    // A browser without the geolocation API (a plain-http page in Safari,
    // for one). Injected before the page loads.
    await page.addInitScript(() => {
      Object.defineProperty(navigator, 'geolocation', { get: () => undefined });
    });
    await seedReturningVisitor(page);
    const search = new SearchPage(page);
    await search.open();
    await search.pinDepartureDate(PINNED_DATE);
    await expect(search.resultCards.first()).toBeVisible();

    await expect(search.geoNote).toBeHidden();               // quiet until asked
    await search.useMyLocation.click();
    await expect(search.geoNote).toBeVisible();
    await expect(search.geoNote).toContainText('type your town');
  });
});
