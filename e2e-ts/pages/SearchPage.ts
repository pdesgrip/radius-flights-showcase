import { expect, type Locator, type Page, type Request } from '@playwright/test';
import { ResultCard } from './ResultCard';

export const SEARCH_URL = '**/api/search';

/**
 * The one page of Radius Flights: the search console at the top, the airport
 * board, and the result cards. Locators are roles, labels and test ids —
 * never layout classes.
 */
export class SearchPage {
  readonly locationInput: Locator;
  readonly destinationInput: Locator;
  readonly destinationSuggestions: Locator;
  readonly useMyLocation: Locator;
  readonly tryAmsterdam: Locator;
  readonly departureDate: Locator;
  readonly returnDate: Locator;
  readonly directOnly: Locator;
  readonly airportParking: Locator;
  readonly radiusSlider: Locator;

  readonly demoBanner: Locator;
  readonly demoFooter: Locator;
  readonly startPrompt: Locator;
  readonly rememberNote: Locator;
  readonly geoNote: Locator;
  readonly hiddenNote: Locator;
  readonly estimateNote: Locator;
  readonly quotaNote: Locator;
  readonly failNote: Locator;
  readonly providerNote: Locator;
  readonly airportBoard: Locator;
  /** The "Destination only" label on the board row of an in-range destination. */
  readonly boardDestinationLabel: Locator;
  /** The note shown when the destination is the only airport in range. */
  readonly destinationNote: Locator;

  readonly results: Locator;
  readonly resultsHeading: Locator;
  readonly resultCards: Locator;
  /** The error block a failed or refused search leaves in place of the cards. */
  readonly searchError: Locator;
  /** The polite live region that announces what happened to a search. */
  readonly searchStatus: Locator;

  constructor(readonly page: Page) {
    this.locationInput = page.getByTestId('location-input');
    this.destinationInput = page.getByTestId('destination-input');
    this.destinationSuggestions = page.getByTestId('destination-suggestions');
    this.useMyLocation = page.getByRole('button', { name: 'Use my current location' });
    this.tryAmsterdam = page.getByRole('button', { name: 'Try Amsterdam' });
    this.departureDate = page.getByTestId('departure-date');
    this.returnDate = page.getByTestId('return-date');
    this.directOnly = page.getByRole('button', { name: 'Direct only' });
    this.airportParking = page.getByRole('button', { name: 'Airport parking' });
    this.radiusSlider = page.getByRole('slider', { name: 'Driving radius in minutes' });

    this.demoBanner = page.getByTestId('demo-banner');
    this.demoFooter = page.getByTestId('demo-footer');
    this.startPrompt = page.getByTestId('start-prompt');
    this.rememberNote = page.getByTestId('remember-note');
    this.geoNote = page.getByTestId('geo-note');
    this.hiddenNote = page.getByTestId('hidden-note');
    this.estimateNote = page.getByTestId('estimate-note');
    this.quotaNote = page.getByTestId('quota-note');
    this.failNote = page.getByTestId('fail-note');
    this.providerNote = page.getByTestId('provider-note');
    this.airportBoard = page.getByTestId('airport-board');
    this.boardDestinationLabel = page.getByTestId('board-destination');
    this.destinationNote = page.getByTestId('destination-note');

    this.results = page.getByTestId('results');
    this.resultsHeading = page.getByRole('heading', { level: 2, name: /^Flights/ });
    this.resultCards = page.getByTestId('result-card');
    this.searchError = page.getByRole('alert');
    this.searchStatus = page.getByRole('status', { name: 'Search status' });
  }

  async open(): Promise<void> {
    await this.page.goto('/');
  }

  /** Whether the server marked the page as the demo before any request. */
  async servedAsDemo(): Promise<boolean> {
    return (await this.page.evaluate(() => document.documentElement.dataset['demo'])) === 'true';
  }

  /** Move the radius slider as a drag does: set the value, then an input event. */
  async setRadius(minutes: number): Promise<void> {
    await this.radiusSlider.evaluate((el, m) => {
      const input = el as HTMLInputElement;
      input.value = String(m);
      input.dispatchEvent(new Event('input', { bubbles: true }));
    }, minutes);
  }

  async pinDepartureDate(isoDate: string): Promise<void> {
    await this.departureDate.fill(isoDate);
  }

  card(index: number): ResultCard {
    return new ResultCard(this.resultCards.nth(index));
  }

  /** The results region has finished whatever search owned it. */
  async expectSettled(): Promise<void> {
    await expect(this.results).toHaveAttribute('aria-busy', 'false');
  }

  /** Toggle a chip that triggers a search, and wait for that search's response. */
  async toggleAndSearch(chip: Locator): Promise<void> {
    const response = this.page.waitForResponse(SEARCH_URL);
    await chip.click();
    await response;
  }

  /** Record every search request the page sends from now on. */
  recordSearchRequests(): Request[] {
    const sent: Request[] = [];
    this.page.on('request', (request) => {
      if (request.url().includes('/api/search')) sent.push(request);
    });
    return sent;
  }

  /** Record every call to the API, whatever the endpoint. */
  recordApiRequests(): string[] {
    const urls: string[] = [];
    this.page.on('request', (request) => {
      if (request.url().includes('/api/')) urls.push(request.url());
    });
    return urls;
  }
}
