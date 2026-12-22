import type { FullConfig } from '@playwright/test';
import { assertDemoServer } from './support/demoGuard';

/**
 * Runs once, after Playwright has started (or decided to reuse) the server
 * and before any test: the server must be the demo, or the whole run stops
 * here. This holds for a spawned server and for one found already running
 * on the port (reuseExistingServer), which webServer checks on /healthz only.
 */
export default async function globalSetup(config: FullConfig): Promise<void> {
  const baseURL = config.projects[0]?.use.baseURL;
  if (!baseURL) throw new Error('playwright.config.ts: no baseURL configured');
  await assertDemoServer(baseURL);
}
