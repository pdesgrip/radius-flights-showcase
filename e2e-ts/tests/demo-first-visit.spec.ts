import { test, expect } from '../support/fixtures';
import { SearchPage } from '../pages/SearchPage';

const BANNER = 'Demo — fictional fares and estimated drive times. Nothing here is a real price.';

test.describe('demo mode: a first visit', () => {
  test('shows the banner, the footer line and "Try Amsterdam" before any request', async ({ page }) => {
    const search = new SearchPage(page);
    const apiCalls = search.recordApiRequests();

    await search.open();

    // The server marked the page as the demo — known before any request.
    expect(await search.servedAsDemo()).toBe(true);
    await expect(search.demoBanner).toBeVisible();
    await expect(search.demoBanner).toHaveText(BANNER);
    await expect(search.demoFooter).toBeVisible();
    await expect(search.demoFooter).toHaveText(BANNER);
    await expect(search.tryAmsterdam).toBeVisible();

    // A first visit: nothing is searched, the page asks where to start.
    await expect(search.startPrompt).toBeVisible();
    await expect(search.startPrompt).toHaveText('Choose where you start from, or use your location.');
    await expect(search.resultCards).toHaveCount(0);
    await expect(search.locationInput).toHaveValue('');

    // The banner cost no request: the page came marked. Give any stray
    // request a moment to show up before asserting there was none.
    await expect.poll(() => apiCalls.length, { timeout: 1_000 }).toBe(0);
  });
});
