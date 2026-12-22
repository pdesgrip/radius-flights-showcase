import { test, expect } from '../support/fixtures';
import { SEARCH_URL } from '../pages/SearchPage';
import type { Route } from '@playwright/test';

/**
 * The mock provider has no quota, so the real response is fetched and
 * patched in flight: airports the supplier's quota would not let the app ask
 * about come back as `rate_limited`, with a reset time.
 */
async function limitAirports(route: Route, airports: string[], resetSeconds: number): Promise<void> {
  const response = await route.fetch();
  const data = (await response.json()) as Record<string, unknown>;
  data['rate_limited'] = airports;
  data['rate_limit_reset_seconds'] = resetSeconds;
  await route.fulfill({ response, json: data });
}

test.describe('degrading honestly: the flight-data quota', () => {
  test('names the airports, counts down, and offers a retry that is a real search', async ({ returningVisitor: search }) => {
    await search.page.route(SEARCH_URL, (route) => limitAirports(route, ['BRE', 'CGN', 'DUS'], 40));
    await search.toggleAndSearch(search.airportParking);

    await expect(search.quotaNote).toBeVisible();
    await expect(search.quotaNote).toContainText('Flight-data quota reached for BRE, CGN, DUS');
    await expect(search.quotaNote).toContainText('try again in about 40 s');
    const retry = search.quotaNote.getByRole('button', { name: 'retry' });
    await expect(retry).toBeDisabled();                     // not before the window resets
    await expect(search.failNote).toBeHidden();             // a quota refusal is not a failure
    await expect(search.resultCards.first()).toBeVisible(); // the airports that were served still show
    await search.page.unroute(SEARCH_URL);

    await search.page.route(SEARCH_URL, (route) => limitAirports(route, ['BRE'], 0));
    await search.toggleAndSearch(search.airportParking);
    await expect(search.quotaNote).toContainText('try again now');
    await expect(retry).toBeEnabled();
    await search.page.unroute(SEARCH_URL);

    const response = search.page.waitForResponse(SEARCH_URL);
    await retry.click();                                    // the retry is a real search
    await response;
    await expect(search.quotaNote).toBeHidden();
  });
});
