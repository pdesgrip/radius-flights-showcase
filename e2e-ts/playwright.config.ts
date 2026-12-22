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
  // Before any test: the server must be the demo (support/demoGuard.ts),
  // whether Playwright spawned it or found it already running on the port.
  globalSetup: './global-setup.ts',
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
    // Demo mode, and nothing inherited from the shell that could change
    // how the demo behaves: an exported BETA_PASSWORD would put a 401 gate
    // in front of the page; the provider keys are blanked as the Python
    // UI fixture does (demo ignores them anyway — belt and braces).
    env: {
      APP_ENV: 'demo',
      WEB_CONCURRENCY: '1',
      BETA_PASSWORD: '',
      DUFFEL_API_KEY: '',
      KIWI_API_KEY: '',
      ORS_API_KEY: '',
    },
    // A server already on the port is reused locally — but only after the
    // global setup has confirmed it is the demo.
    reuseExistingServer: !CI,
    timeout: 60_000,
    stdout: 'ignore',
    stderr: 'pipe',
  },
});
