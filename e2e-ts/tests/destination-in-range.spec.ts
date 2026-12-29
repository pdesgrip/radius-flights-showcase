import { test, expect } from '../support/fixtures';
import { PINNED_DATE } from '../support/fixtures';
import { SEARCH_URL } from '../pages/SearchPage';
import type { Response } from '@playwright/test';

/** A search response matched on its request body, not the URL alone. */
const searchTo = (iata: string) => (r: Response): boolean =>
  r.url().includes('/api/search') && (r.request().postDataJSON() as { destination: string }).destination === iata;

const NOTE = 'AMS is your destination and the only airport within your driving radius. Widen the radius or choose another destination.';

test.describe('the destination is never an origin', () => {
  test('from Amsterdam to AMS at a 30-minute radius the page says so, and the next search clears it', async ({ firstVisit: search }) => {
    await search.pinDepartureDate(PINNED_DATE);
    // "Try Amsterdam" picks the town and searches the default destination.
    const first = search.page.waitForResponse(SEARCH_URL);
    await search.tryAmsterdam.click();
    await first;
    await expect(search.resultCards.first()).toBeVisible();
    await search.expectSettled();

    // Destination AMS: still searched from the other airports in range.
    const second = search.page.waitForResponse(searchTo('AMS'));
    await search.destinationInput.fill('AMS');
    await search.destinationSuggestions.getByRole('button', { name: /Schiphol/ }).click();
    const withOthers = (await (await second).json()) as { skipped_destination: string | null; results: unknown[] };
    expect(withOthers.skipped_destination).toBe('AMS');
    expect(withOthers.results.length).toBeGreaterThan(0);
    await expect(search.boardDestinationLabel).toHaveText('Destination only');
    await expect(search.destinationNote).toBeHidden();

    // Radius down to 30 minutes: AMS is the only airport in reach.
    const third = search.page.waitForResponse(searchTo('AMS'));
    await search.setRadius(30);
    const only = (await (await third).json()) as { skipped_destination: string | null; results: unknown[] };
    expect(only).toMatchObject({ skipped_destination: 'AMS', results: [] });
    await expect(search.destinationNote).toBeVisible();
    await expect(search.destinationNote).toHaveText(NOTE);
    await expect(search.searchStatus).toHaveText(NOTE);
    await expect(search.resultCards).toHaveCount(0);

    // An ordinary search again clears all of it.
    const fourth = search.page.waitForResponse(searchTo('AMS'));
    await search.setRadius(120);
    await fourth;
    await expect(search.destinationNote).toBeHidden();
    await expect(search.searchStatus).not.toHaveText(NOTE);
  });
});
