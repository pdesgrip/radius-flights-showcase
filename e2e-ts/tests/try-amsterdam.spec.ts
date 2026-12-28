import { test, expect } from '../support/fixtures';
import { PINNED_DATE } from '../support/fixtures';
import { AMSTERDAM } from '../support/api';
import { SEARCH_URL } from '../pages/SearchPage';

interface SearchResponse {
  demo: boolean;
  provider: string;
  drive_times_estimated: boolean;
  results: unknown[];
}

test.describe('the core journey: one tap on "Try Amsterdam"', () => {
  test('picks the town, sends exactly one search and shows fictional fares', async ({ firstVisit: search }) => {
    const sent = search.recordSearchRequests();
    await search.pinDepartureDate(PINNED_DATE);

    const responsePromise = search.page.waitForResponse(SEARCH_URL);
    await search.tryAmsterdam.click();
    const data = (await (await responsePromise).json()) as SearchResponse;

    // The response says what it is: demo, mock provider, estimated drives.
    expect(data.demo).toBe(true);
    expect(data.provider).toBe('mock');
    expect(data.drive_times_estimated).toBe(true);
    expect(data.results.length).toBeGreaterThan(0);

    // The page follows it.
    await expect(search.locationInput).toHaveValue('Amsterdam, NL');
    await expect(search.resultCards).toHaveCount(data.results.length);
    await search.card(0).expectEuroTotal();
    await expect(search.estimateNote).toBeVisible();          // estimated drive times, said on the page
    await expect(search.estimateNote).toHaveText(             // ... as the demo's design, never as a fault
      'Demo: drive times are straight-line estimates, so door-to-door times and fuel costs are approximate.',
    );
    await expect(search.airportBoard).toContainText('AMS');
    await expect(search.providerNote).toContainText('data: mock provider');
    await expect(search.demoBanner).toBeVisible();            // still there with results on screen
    await expect(search.rememberNote).toBeVisible();          // adopted like a town picked by hand
    await expect(search.resultsHeading).toHaveText(/^Flights · \d+ options?$/);

    // Exactly one search went out, from Amsterdam, to the default destination.
    expect(sent).toHaveLength(1);
    const body = sent[0]?.postDataJSON() as { lat: number; lon: number; destination: string };
    expect(body).toMatchObject({ lat: AMSTERDAM.lat, lon: AMSTERDAM.lon, destination: 'ARN' });
  });
});
