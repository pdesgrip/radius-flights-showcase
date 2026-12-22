import { request } from '@playwright/test';

/**
 * The one check that keeps this suite harmless: the server it is about to
 * drive must be the DEMO. The app stamps `data-demo="true"` on the <html>
 * element only when it runs with APP_ENV=demo (app/main.py, DEMO_MARK) —
 * the mode in which the mock provider and estimated drive times are forced
 * and no supplier is ever called. /healthz says nothing about the mode and
 * is exempt from the beta gate, so it is not enough on its own.
 */
export const DEMO_MARK = 'data-demo="true"';

export class NotADemoServerError extends Error {
  override readonly name = 'NotADemoServerError';
}

export async function assertDemoServer(baseURL: string): Promise<void> {
  const api = await request.newContext({ baseURL });
  try {
    const health = await api.get('/healthz');
    if (!health.ok()) {
      throw new NotADemoServerError(`${baseURL}/healthz answered ${health.status()} — no server to test.`);
    }
    const page = await api.get('/');
    if (page.status() === 401) {
      throw new NotADemoServerError(
        `${baseURL} answered 401: a beta gate is active (BETA_PASSWORD is set in the server's environment). ` +
          'Start the demo server with BETA_PASSWORD empty — playwright.config.ts does this for the server it spawns.',
      );
    }
    if (!page.ok()) {
      throw new NotADemoServerError(`${baseURL}/ answered ${page.status()}.`);
    }
    const html = await page.text();
    if (!html.includes(DEMO_MARK)) {
      throw new NotADemoServerError(
        `${baseURL} is NOT in demo mode (the page carries no ${DEMO_MARK}). Refusing to run: a server in ` +
          'development or production mode could forward these searches to a real flight supplier. ' +
          'Stop whatever is on that port, or start the app with APP_ENV=demo.',
      );
    }
  } finally {
    await api.dispose();
  }
}
