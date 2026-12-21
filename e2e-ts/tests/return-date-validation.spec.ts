import { test, expect } from '../support/fixtures';
import { PINNED_DATE } from '../support/fixtures';
import { SEARCH_URL } from '../pages/SearchPage';

const MESSAGE = 'Return date must be after the departure date — adjust the dates above.';

test.describe('form validation: the return date', () => {
  test('a return on or before the departure is refused before any request', async ({ returningVisitor: search }) => {
    // Hold every search the page might try to send, and count them.
    const attempted: string[] = [];
    await search.page.route(SEARCH_URL, (route) => {
      attempted.push(route.request().url());
      // never fulfilled: a request here is the failure
    });

    // On the departure day.
    await search.returnDate.fill(PINNED_DATE);
    await expect(search.searchError).toHaveText(MESSAGE);
    await expect(search.searchError.getByRole('button', { name: 'retry' })).toHaveCount(0); // retrying cannot help
    await expect(search.searchStatus).toHaveText(MESSAGE);
    await expect(search.resultCards).toHaveCount(0);                                         // no stale cards under the message
    await expect(search.resultsHeading).toHaveText('Flights');
    await search.expectSettled();

    // Before it.
    await search.returnDate.fill('2026-08-20');
    await expect(search.searchError).toHaveText(MESSAGE);
    await expect.poll(() => attempted.length, { timeout: 1_000 }).toBe(0);

    // Corrected: a normal round-trip search again.
    await search.page.unroute(SEARCH_URL);
    const response = search.page.waitForResponse(SEARCH_URL);
    await search.returnDate.fill('2026-09-05');
    await response;
    await search.expectSettled();
    await expect(search.searchError).toHaveCount(0);
    await expect(search.resultCards.first()).toBeVisible();
    await expect(search.resultCards.first()).toContainText('OUT');
  });
});
