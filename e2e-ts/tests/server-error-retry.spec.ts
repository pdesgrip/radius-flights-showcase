import { test, expect } from '../support/fixtures';
import { SEARCH_URL } from '../pages/SearchPage';

test.describe('error state: a search that fails', () => {
  test('shows an error block with a working retry, and never leaves stale cards', async ({ returningVisitor: search }) => {
    // A server error, mocked at the network layer.
    await search.page.route(SEARCH_URL, (route) => route.fulfill({ status: 500, body: 'boom' }));
    await search.toggleAndSearch(search.airportParking);

    await expect(search.searchError).toBeVisible();
    await expect(search.searchError).toHaveText('Search failed — server error 500. retry');
    await expect(search.resultCards).toHaveCount(0);
    await expect(search.results).toHaveAttribute('aria-busy', 'false');
    await expect(search.resultsHeading).toHaveText('Flights');
    await expect(search.searchStatus).toHaveText('Search failed — server error 500');

    // The retry is a real search once the server answers again.
    await search.page.unroute(SEARCH_URL);
    const retry = search.searchError.getByRole('button', { name: 'retry' });
    const response = search.page.waitForResponse(SEARCH_URL);
    await retry.click();
    await response;
    await expect(search.resultCards.first()).toBeVisible();
    await expect(search.searchError).toHaveCount(0);
    await expect(search.resultsHeading).toHaveText(/^Flights · \d+ options?$/);

    // No server at all.
    await search.page.route(SEARCH_URL, (route) => route.abort());
    await search.airportParking.click();
    await expect(search.searchError).toHaveText('Search failed — the server could not be reached. retry');
    await expect(search.resultCards).toHaveCount(0);
  });
});
