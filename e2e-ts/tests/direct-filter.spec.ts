import { test, expect } from '../support/fixtures';

test.describe('filters', () => {
  test('"Direct only" removes the one-stop flights and says how many it hid', async ({ returningVisitor: search }) => {
    const before = await search.resultCards.count();
    expect(before).toBeGreaterThan(1);

    await search.toggleAndSearch(search.directOnly);
    await expect(search.directOnly).toHaveAttribute('aria-pressed', 'true');

    await expect(search.hiddenNote).toBeVisible();
    await expect(search.hiddenNote).toContainText('hidden by your filters');
    await expect(search.hiddenNote.getByRole('button', { name: 'show everything' })).toBeVisible();

    // Fewer cards, and every survivor is direct.
    await expect.poll(() => search.resultCards.count()).toBeLessThan(before);
    const after = await search.resultCards.count();
    for (let i = 0; i < after; i++) {
      await search.card(i).expectDirect();
    }
  });
});
