import { defineConfig, devices } from '@playwright/test';

/**
 * Radius Flights — TypeScript Playwright slice.
 *
 * Runs ONLY against the app in demo mode: Playwright starts the real server
 * itself (`webServer` below) with APP_ENV=demo, which forces the built-in
 * mock flight provider and straight-line drive-time estimates whatever keys
 * exist on the machine. No fare supplier is ever called and no secret is
 * needed. The Python suites (../tests, ../tests_ui) are untouched by this.
 */
const PORT = 8767;
const BASE_URL = `http://127.0.0.1:${PORT}`;
const CI = !!process.env.CI;

export default defineConfig({
  testDir: './tests',
  fullyParallel: true,
  forbidOnly: CI,
  // No retries anywhere: a flaky test fails, where its cause can be fixed.
  // Traces are kept for failures instead (retain-on-failure below).
  retries: 0,
  ...(CI ? { workers: 2 } : {}),
  reporter: [['list'], ['html', { open: 'never' }]],
  timeout: 30_000,
  expect: { timeout: 10_000 },
  use: {
    baseURL: BASE_URL,
    testIdAttribute: 'data-testid',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    locale: 'en-GB',
    timezoneId: 'Europe/Amsterdam',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    // `python` is whatever is on PATH — the repo's virtualenv when it is
    // activated (see README.md in this folder).
    command: `python -m uvicorn app.main:app --host 127.0.0.1 --port ${PORT}`,
    cwd: '..',
    url: `${BASE_URL}/healthz`,
    env: { APP_ENV: 'demo', WEB_CONCURRENCY: '1' },
    reuseExistingServer: !CI,
    timeout: 60_000,
    stdout: 'ignore',
    stderr: 'pipe',
  },
});
