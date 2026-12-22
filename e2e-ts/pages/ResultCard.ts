import { expect, type Locator } from '@playwright/test';

/** One flight option as rendered on the page. */
export class ResultCard {
  constructor(readonly root: Locator) {}

  /** The all-in total — the card's headline since the price became the headline. */
  get total(): Locator {
    return this.root.getByTestId('result-total');
  }

  async expectEuroTotal(): Promise<void> {
    await expect(this.total).toContainText('€');
  }

  async expectDirect(): Promise<void> {
    await expect(this.root).toContainText('direct');
  }
}
